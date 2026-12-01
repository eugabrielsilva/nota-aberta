"""Webhook: avisa o sistema do cliente quando uma nota muda de situação (emitida, recusada, cancelada...).

Pedido de uma plataforma de estética automotiva (22/11/2026): o SaaS dele emite a NFS-e das lojas pela nossa API e
precisava saber, sem ficar perguntando, quando a nota saiu ou foi recusada.

Regras:
  - um endereço por conta, só HTTPS e só para IP público (resolvido na hora de cada envio): o servidor não vira
    ferramenta para bater na rede interna do cluster (SSRF);
  - cada envio é assinado: `X-Nota-Assinatura: sha256=<HMAC-SHA256(segredo, timestamp + "." + corpo)>`, com
    `X-Nota-Timestamp`; o segredo aparece uma vez, quando o endereço é cadastrado;
  - quem recebe responde 2xx; senão tenta de novo depois de 30 s e de 5 min (3 tentativas). Cada tentativa fica em
    `webhook_entregas` (as últimas 50 por conta), para a pessoa e o suporte verem o que aconteceu;
  - o envio é fora da requisição que emitiu a nota: um endpoint lento do cliente não segura a emissão.
"""
from __future__ import annotations

import hashlib
import heapq
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from contas import Contas, Erro, _agora

ESQUEMA = """
create table if not exists webhooks (
  usuario_id text primary key references usuarios(id) on delete cascade, url text not null, segredo text not null,
  criado text not null);
create table if not exists webhook_entregas (
  id integer primary key autoincrement, usuario_id text not null, evento text not null, tentativa integer not null,
  status_http integer not null, erro text not null default '', criada text not null);
"""
ESPERAS = (0, 30, 300)  # segundos antes de cada tentativa
TIMEOUT = 10
GUARDAR_ENTREGAS = 50


def url_valida(url: str, resolver: Callable[[str], list[str]] | None = None) -> str:
    """Devolve a URL se for HTTPS para host público; senão Erro 422. `resolver` só para teste."""
    u = urllib.parse.urlsplit(str(url or "").strip())
    if u.scheme != "https" or not u.hostname or u.username or u.password or len(url) > 500:
        raise Erro(422, "webhook_invalido", "o webhook precisa ser um endereço https:// público, sem usuário e senha")
    ips = (resolver or _resolver)(u.hostname)
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
        raise Erro(422, "webhook_invalido", "o endereço do webhook não pode apontar para rede interna ou local")
    return url.strip()


def _resolver(host: str) -> list[str]:
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
    except OSError:
        return []


def assinar(segredo: str, timestamp: str, corpo: bytes) -> str:
    return "sha256=" + hmac.new(segredo.encode(), timestamp.encode() + b"." + corpo, hashlib.sha256).hexdigest()


class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    """Redirecionamento não é seguido: um endereço público poderia mandar o envio para um IP interno (SSRF)."""

    def redirect_request(self, *args, **kwargs):
        return None


_ABRIDOR = urllib.request.build_opener(_SemRedirecionar)


def _post(url: str, corpo: bytes, cabecalhos: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, data=corpo, method="POST", headers=cabecalhos)
    try:
        with _ABRIDOR.open(req, timeout=TIMEOUT) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, f"HTTP {e.code}"
    except (urllib.error.URLError, OSError) as e:
        return 0, type(e).__name__


class Webhooks:
    def __init__(self, contas: Contas, *, enviar: Callable[[str, bytes, dict], tuple[int, str]] = _post,
                 resolver: Callable[[str], list[str]] | None = None, esperas: tuple[int, ...] = ESPERAS,
                 relogio: Callable[[], float] = time.time, em_segundo_plano: bool = True):
        self.c, self.enviar, self.resolver, self.esperas, self.relogio = contas, enviar, resolver, esperas, relogio
        self.c.bd.executescript(ESQUEMA)
        self._fila: list[tuple[float, int, dict]] = []
        self._seq = 0
        self._cond = threading.Condition()
        if em_segundo_plano:
            threading.Thread(target=self._trabalhar, daemon=True, name="webhooks").start()

    # ------------------------------------------------------------ cadastro

    def definir(self, usuario_id: str, url: str) -> dict:
        url = url_valida(url, self.resolver)
        segredo = "whsec_" + secrets.token_urlsafe(32)
        with self.c.trava:
            self.c.bd.execute("insert or replace into webhooks values (?, ?, ?, ?)", (usuario_id, url, segredo, _agora()))
        return {"url": url, "segredo": segredo, "aviso": "guarde o segredo agora: ele não aparece de novo"}

    def ver(self, usuario_id: str) -> dict:
        w = self.c.bd.execute("select url, criado from webhooks where usuario_id = ?", (usuario_id,)).fetchone()
        entregas = [dict(r) for r in self.c.bd.execute(
            "select evento, tentativa, status_http, erro, criada from webhook_entregas where usuario_id = ? "
            "order by id desc limit 20", (usuario_id,))]
        return {"webhook": dict(w) if w else None, "entregas": entregas}

    def apagar(self, usuario_id: str) -> bool:
        with self.c.trava:
            return self.c.bd.execute("delete from webhooks where usuario_id = ?", (usuario_id,)).rowcount == 1

    # ------------------------------------------------------------ eventos

    def nota_mudou(self, tipo: str, empresa_id: str, nota: dict) -> None:
        """Gancho dos emissores: `tipo` é "nfse" ou "nfe"; `nota` já é a versão pública (a mesma da API)."""
        # A empresa pode estar em várias contas (empresa_usuarios): cada uma recebe no próprio webhook, se tiver um.
        for usuario_id in self.c.usuarios_da_empresa(empresa_id):
            self.publicar(usuario_id, f"{tipo}.{nota.get('status')}", {"empresa_id": empresa_id, "nota": nota})

    def publicar(self, usuario_id: str, evento: str, dados: dict) -> None:
        if not self.c.bd.execute("select 1 from webhooks where usuario_id = ?", (usuario_id,)).fetchone():
            return
        item = {"usuario_id": usuario_id, "evento": evento, "dados": dados, "tentativa": 0,
                "id": "evt_" + secrets.token_urlsafe(12), "criado": _agora()}
        self._agendar(item, 0)

    def testar(self, usuario_id: str) -> dict:
        """Envia agora, na hora, um evento `teste` e devolve o resultado (botão "Enviar teste" do painel)."""
        item = {"usuario_id": usuario_id, "evento": "teste", "dados": {"mensagem": "webhook da Nota Aberta funcionando"},
                "tentativa": 0, "id": "evt_" + secrets.token_urlsafe(12), "criado": _agora()}
        status, erro = self._entregar(item, refazer=False)
        # "motivo", não "erro": `erro` é a chave do formato de falha da API e confundiria quem integra.
        return {"status_http": status, "ok": 200 <= status < 300, "motivo": erro}

    # ------------------------------------------------------------ entrega

    def _agendar(self, item: dict, espera: float) -> None:
        with self._cond:
            self._seq += 1
            heapq.heappush(self._fila, (self.relogio() + espera, self._seq, item))
            self._cond.notify()

    def processar_pendentes(self) -> int:
        """Entrega o que já venceu (o laço de fundo chama; teste chama direto). Devolve quantos tentou."""
        feitos = 0
        while True:
            with self._cond:
                if not self._fila or self._fila[0][0] > self.relogio():
                    return feitos
                _, _, item = heapq.heappop(self._fila)
            self._entregar(item)
            feitos += 1

    def _trabalhar(self) -> None:
        while True:
            with self._cond:
                espera = (self._fila[0][0] - self.relogio()) if self._fila else 60
                if espera > 0:
                    self._cond.wait(timeout=min(espera, 60))
            try:
                self.processar_pendentes()
            except Exception:  # noqa: BLE001 (o laço de fundo não pode morrer por um envio ruim)
                time.sleep(1)

    def _entregar(self, item: dict, refazer: bool = True) -> tuple[int, str]:
        w = self.c.bd.execute("select url, segredo from webhooks where usuario_id = ?", (item["usuario_id"],)).fetchone()
        if not w:
            return 0, "sem webhook"
        corpo = json.dumps({"id": item["id"], "evento": item["evento"], "criado": item["criado"], "dados": item["dados"]},
                           ensure_ascii=False).encode()
        ts = str(int(self.relogio()))
        try:
            url = url_valida(w["url"], self.resolver)  # de novo na hora: o DNS pode ter mudado desde o cadastro
            status, erro = self.enviar(url, corpo, {"Content-Type": "application/json", "User-Agent": "NotaAberta-Webhook/1",
                                                    "X-Nota-Evento": item["evento"], "X-Nota-Timestamp": ts,
                                                    "X-Nota-Assinatura": assinar(w["segredo"], ts, corpo)})
        except Erro as e:
            status, erro = 0, e.mensagem
        item["tentativa"] += 1
        with self.c.trava:
            self.c.bd.execute("insert into webhook_entregas (usuario_id, evento, tentativa, status_http, erro, criada) "
                              "values (?, ?, ?, ?, ?, ?)", (item["usuario_id"], item["evento"], item["tentativa"], status,
                                                            erro[:200], _agora()))
            self.c.bd.execute("delete from webhook_entregas where usuario_id = ? and id not in (select id from "
                              "webhook_entregas where usuario_id = ? order by id desc limit ?)",
                              (item["usuario_id"], item["usuario_id"], GUARDAR_ENTREGAS))
        if refazer and not 200 <= status < 300 and item["tentativa"] < len(self.esperas):
            self._agendar(item, self.esperas[item["tentativa"]])
        return status, erro
