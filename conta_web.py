"""Rotas da conta: login com Google, empresas, certificado, emissão, notas, chaves de API e plano.

Autenticação: cookie de sessão `na_sessao` (HttpOnly, Secure, SameSite=Lax) para a página, ou
`Authorization: Bearer na_...` para sistema e agente. Toda escrita pelo cookie exige o cabeçalho `X-Nota: 1`, que um
formulário de outro site não consegue mandar (CSRF); pela chave de API ele não é preciso.

Ambiente da emissão: produção restrita (sem valor fiscal) por padrão. Produção só com `NOTA_PRODUCAO=1` no servidor.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import time
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from typing import ClassVar

import app_nativo
import cofre
import oauth
import pdf_link
import planos as planos_mod
import rtc_nfse
from contador import Contador
from contas import Contas, Erro
from emissor import Emissor
from emissor_nfe import EmissorNfe
from webhook import Webhooks

COOKIE = "na_sessao"
COOKIE_OAUTH = "na_oauth"
COOKIE_VOLTA = "na_volta"
COOKIE_APP = "na_app"  # desafio do app de iPhone, da ida ao Google até a volta (app_nativo.py)
VOLTAS = ("/operacao",)


class Resultado:
    def __init__(self, status: int, corpo: object = None, *, redirecionar: str = "", cookies: list[str] | None = None,
                 bruto: bytes | None = None, tipo: str = "", arquivo: str = ""):
        self.status, self.corpo, self.redirecionar, self.cookies = status, corpo, redirecionar, cookies or []
        self.bruto, self.tipo, self.arquivo = bruto, tipo, arquivo  # arquivo: nome do download (só [A-Za-z0-9.-])


def danfe(nfe_proc: str) -> bytes:
    """DANFE (PDF da NF-e) pela BrazilFiscalReport (LGPL, a mesma do emissor da casa), a partir do nfeProc autorizado."""
    try:
        from brazilfiscalreport.danfe import Danfe
    except ImportError:
        raise Erro(503, "danfe_desligado", "o gerador de DANFE não está instalado neste servidor; baixe o XML") from None
    return bytes(Danfe(xml=nfe_proc).output())


def danfse(nfse_xml: str, env: dict) -> bytes:
    """PDF oficial da NFS-e pelo DANFSe Service da Receita (Go), que roda ao lado em DANFSE_URL."""
    import urllib.error
    import urllib.request
    base = env.get("DANFSE_URL", "")
    if not base:
        raise Erro(503, "danfse_desligado", "o gerador de PDF não está ligado neste servidor")
    req = urllib.request.Request(base.rstrip("/") + "/api/danfse", data=nfse_xml.encode(), method="POST",
                                 headers={"Content-Type": "application/xml"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except (urllib.error.URLError, OSError):
        raise Erro(502, "danfse_falhou", "o gerador de PDF não respondeu; tente de novo") from None


def _cookie(nome: str, valor: str, idade: int) -> str:
    return f"{nome}={valor}; Path=/; Max-Age={idade}; HttpOnly; Secure; SameSite=Lax"


class Conta:
    def __init__(self, contas: Contas, *, base: str, planos: planos_mod.Planos | None = None, emissor: Emissor | None = None,
                 emissor_nfe: EmissorNfe | None = None,
                 env: dict | None = None, webhooks: Webhooks | None = None, contador: Contador | None = None):
        self.c, self.base, self.env = contas, base.rstrip("/"), env if env is not None else os.environ
        self.planos = planos or planos_mod.Planos()
        self.emissor = emissor or Emissor(contas, producao=self.env.get("NOTA_PRODUCAO") == "1")
        self.emissor_nfe = emissor_nfe or EmissorNfe(contas, producao=self.emissor.producao)
        self.webhooks = webhooks or Webhooks(contas)
        self.contador = contador or Contador(contas, env=self.env)
        self.emissor.ao_mudar = self.emissor_nfe.ao_mudar = self.webhooks.nota_mudou

    def _plano(self, u: dict) -> dict:
        """Plano do cadastro inteiro: pago num e-mail de um login vale para todos os logins do mesmo cadastro."""
        return self.planos.do_cadastro(self.c.emails_do_cadastro(u["id"]) or [u["email"]])

    # ---------------------------------------------------------------- portas

    def tratar(self, metodo: str, caminho: str, consulta: str, cab: dict, corpo: bytes) -> Resultado:
        try:
            return self._rotear(metodo, caminho, urllib.parse.parse_qs(consulta), cab, corpo)
        except Erro as e:
            return Resultado(e.status, {"erro": {"codigo": e.codigo, "mensagem": e.mensagem}})
        except cofre.CofreIndisponivel:
            return Resultado(503, {"erro": {"codigo": "cofre_indisponivel", "mensagem": "o cofre de certificados está fora do ar"}})

    def _cookies(self, cab: dict) -> dict:
        jar = SimpleCookie()
        try:
            jar.load(cab.get("cookie", ""))
        except CookieError:  # cookie malformado de outro site no mesmo domínio: ignora
            return {}
        return {k: m.value for k, m in jar.items()}

    def _quem(self, cab: dict) -> tuple[dict | None, bool]:
        """(usuário, veio por chave de API)."""
        aut = cab.get("authorization", "")
        if aut.lower().startswith("bearer "):
            u = self.c.usuario_da_chave(aut[7:].strip())
            if not u:
                raise Erro(401, "chave_invalida", "chave de API inválida ou revogada")
            return u, True
        return self.c.usuario_da_sessao(self._cookies(cab).get(COOKIE, "")), False

    def _exigir(self, cab: dict, metodo: str) -> dict:
        u, por_chave = self._quem(cab)
        if not u:
            raise Erro(401, "sem_sessao", "entre com o Google ou use uma chave de API")
        if metodo != "GET" and not por_chave and cab.get("x-nota") != "1":
            raise Erro(403, "csrf", "pedido sem o cabeçalho X-Nota")
        return u

    @staticmethod
    def _json(corpo: bytes) -> dict:
        try:
            d = json.loads(corpo or b"{}")
        except ValueError:
            raise Erro(400, "json_invalido", "corpo não é JSON") from None
        if not isinstance(d, dict):
            raise Erro(400, "json_invalido", "corpo precisa ser um objeto")
        return d

    @staticmethod
    def _pfx(d: dict) -> bytes:
        try:
            return base64.b64decode(str(d.get("pfx_base64", "")), validate=True)
        except (binascii.Error, ValueError):
            raise Erro(422, "pfx_invalido", "envie o arquivo .pfx em base64") from None

    def _mestra(self) -> bytes:
        return cofre.chave_mestra(self.env)

    # ------------------------------------------------- PDF por link assinado (pdf_link.py)

    # Por tipo: a tabela e a coluna com o XML autorizado de onde o PDF sai. O link vale só para nota `emitida`.
    _PDF: ClassVar[dict] = {"nfse": ("notas", "nfse_xml"), "nfe": ("nfe_notas", "xml")}

    def _pdf_bytes(self, tipo: str, xml: str) -> bytes:
        return danfse(xml, self.env) if tipo == "nfse" else danfe(xml)

    def _com_pdf(self, tipo: str, eid: str, notas: list[dict]) -> list[dict]:
        """Acrescenta `pdf_url` (link assinado, sem login, 7 dias) e `pdf_url_vence` às notas emitidas que têm o XML
        autorizado guardado; as outras levam `pdf_url: null` (recusada, pendente, cancelada, sem XML)."""
        tabela, coluna = self._PDF[tipo]
        ids = [n["id"] for n in notas if n.get("status") == "emitida"]
        com_xml = {r[0] for r in self.c.bd.execute(
            f"select id from {tabela} where empresa_id = ? and status = 'emitida' and {coluna} != '' "
            f"and id in ({','.join('?' * len(ids))})", (eid, *ids)).fetchall()} if ids else set()
        agora = time.time()
        return [n | (pdf_link.link(self.base, self.c.segredo, tipo, eid, n["id"], agora) if n["id"] in com_xml
                     else {"pdf_url": None}) for n in notas]

    def _pdf_publico(self, tipo: str, nota_id: str, q: dict) -> Resultado:
        """GET /conta/pdf/<tipo>/<nota>?ate=&ass=: o PDF da nota, sem login, se o link assinado confere e não venceu.
        Nunca o XML. Assinatura errada, link de outra nota e nota inexistente dão o mesmo 403 (não revela o que existe)."""
        tabela, coluna = self._PDF.get(tipo, ("", ""))
        linha = (self.c.bd.execute(f"select empresa_id, status, {coluna}, chave from {tabela} where id = ?",
                                   (nota_id,)).fetchone() if tabela and pdf_link.ID.fullmatch(nota_id) else None)
        veredito = pdf_link.conferir(self.c.segredo, tipo, linha[0] if linha else "", nota_id, q.get("ate", [""])[0],
                                     q.get("ass", [""])[0], time.time())
        if not linha or veredito == "invalido":
            raise Erro(403, "link_invalido", "link de PDF inválido; peça um novo em listar_notas")
        if veredito == "vencido":
            raise Erro(403, "link_vencido", "link de PDF vencido; peça um novo em listar_notas")
        if linha[1] != "emitida" or not linha[2]:
            raise Erro(404, "pdf_indisponivel", "esta nota não está emitida (cancelada ou sem o XML autorizado)")
        nome = f"{'NFSe' if tipo == 'nfse' else 'NFe'}-{linha[3] or nota_id}.pdf"
        return Resultado(200, bruto=self._pdf_bytes(tipo, linha[2]), tipo="application/pdf",
                         arquivo=nome if re.fullmatch(r"[A-Za-z0-9.-]{1,80}", nome) else "")

    def _pdf_json(self, tipo: str, eid: str, nota_id: str, xml: str, chave: str) -> Resultado:
        """O mesmo PDF em base64 dentro de JSON: é o que as ferramentas MCP `baixar_pdf_nfse`/`baixar_pdf_nfe` devolvem."""
        pdf = self._pdf_bytes(tipo, xml)
        return Resultado(200, {"nota_id": nota_id, "arquivo": f"{'NFSe' if tipo == 'nfse' else 'NFe'}-{chave or nota_id}.pdf",
                               "tipo": "application/pdf", "tamanho": len(pdf),
                               "pdf_base64": base64.b64encode(pdf).decode()}
                         | pdf_link.link(self.base, self.c.segredo, tipo, eid, nota_id, time.time()))

    # ---------------------------------------------------------------- rotas

    def _rotear(self, m: str, caminho: str, q: dict, cab: dict, corpo: bytes) -> Resultado:
        if caminho == "/entrar/google" and m == "GET":
            if not oauth.configurado("google"):
                raise Erro(503, "login_indisponivel", "o login com Google ainda não está configurado neste servidor")
            url, estado = oauth.iniciar("google", self.base)
            # Volta depois do login só para destinos da lista (nunca um endereço livre: seria redirecionamento aberto).
            volta = q.get("volta", [""])[0]
            cookies = [_cookie(COOKIE_OAUTH, estado, 600)] + ([_cookie(COOKIE_VOLTA, volta.strip("/"), 600)]
                                                              if volta in VOLTAS else [])
            # Login aberto pelo app de iPhone: o desafio vai assinado até a volta, que então manda o bilhete ao app
            # em vez de gravar a sessão na janela segura (cujo cookie o WebView do app não vê).
            selado = app_nativo.selar_desafio(self.c.segredo, q.get("app", [""])[0])
            cookies.append(_cookie(COOKIE_APP, selado or "", 600 if selado else 0))
            return Resultado(302, redirecionar=url, cookies=cookies)
        if caminho == "/entrar/google/retorno" and m == "GET":
            estado, _, verif = self._cookies(cab).get(COOKIE_OAUTH, "").partition(".")
            if not estado or q.get("state", [""])[0] != estado:
                raise Erro(400, "estado_invalido", "o login expirou ou veio de outra aba; tente de novo")
            ident = oauth.identidade("google", q.get("code", [""])[0], self.base, verif)
            u = self.c.entrar_google(ident)
            desafio = app_nativo.abrir_desafio(self.c.segredo, self._cookies(cab).get(COOKIE_APP, ""))
            if desafio:
                host = urllib.parse.urlsplit(self.base).hostname or ""
                destino = f"{app_nativo.esquema(host)}://entrar?" + urllib.parse.urlencode(
                    {"t": app_nativo.bilhete(self.c.segredo, u["id"], desafio, time.time())})
                return Resultado(302, redirecionar=destino, cookies=[_cookie(COOKIE_OAUTH, "", 0), _cookie(COOKIE_APP, "", 0),
                                                                     _cookie(COOKIE_VOLTA, "", 0)])
            volta = "/" + self._cookies(cab).get(COOKIE_VOLTA, "")
            return Resultado(302, redirecionar=volta if volta in VOLTAS else "/painel.html",
                             cookies=[_cookie(COOKIE, self.c.emitir_sessao(u["id"]), 14 * 24 * 3600), _cookie(COOKIE_OAUTH, "", 0),
                                      _cookie(COOKIE_VOLTA, "", 0)])
        if caminho == app_nativo.VOLTA and m == "GET":
            uid = app_nativo.trocar(self.c.segredo, q.get("t", [""])[0], q.get("v", [""])[0], time.time())
            if not uid or not self.c.usuario(uid):
                raise Erro(400, "bilhete_invalido", "o login do app expirou ou não confere; entre de novo")
            return Resultado(302, redirecionar="/painel.html", cookies=[_cookie(COOKIE, self.c.emitir_sessao(uid), 14 * 24 * 3600)])
        if caminho == "/sair":
            return Resultado(302, redirecionar="/", cookies=[_cookie(COOKIE, "", 0)])
        if caminho == "/conta/planos" and m == "GET":
            return Resultado(200, {"planos": [p | {"checkout": planos_mod.link_checkout(p)} for p in self.planos.lista],
                                   "sob_medida": planos_mod.sob_medida(), "producao": self.emissor.producao})

        if caminho.startswith(pdf_link.ROTA) and m == "GET":  # link assinado: sem sessão nem chave, de propósito
            tipo, _, nota_id = caminho[len(pdf_link.ROTA):].partition("/")
            return self._pdf_publico(tipo, nota_id, q)

        u = self._exigir(cab, m)
        partes = [p for p in caminho.split("/") if p][1:]  # sem o "conta"
        escopo = u.get("escopo_empresa") or ""
        if escopo:
            # Chave de uma loja só: a própria empresa (e o /eu reduzido a ela). Criar empresa, chave ou webhook, não.
            if partes == ["eu"] and m == "GET":
                return Resultado(200, {"usuario": {"id": u["id"]}, "empresas": [self.c.empresa(u["id"], escopo)],
                                       "escopo_empresa": escopo, "producao": self.emissor.producao})
            if len(partes) < 2 or partes[0] != "empresas" or partes[1] != escopo:
                raise Erro(403, "chave_restrita", "esta chave de API só vale para a empresa dela")
        if partes[:1] == ["contador"]:
            return self._contador(m, u, partes[1:], cab, corpo)
        if partes == ["eu"] and m == "GET":
            plano = self._plano(u)
            return Resultado(200, {"usuario": u, "plano": plano, "empresas": self.c.empresas(u["id"]),
                                   "chaves": self.c.chaves(u["id"]), "producao": self.emissor.producao,
                                   "login_google": oauth.configurado("google")})
        if partes == ["plano", "atualizar"] and m == "POST":
            for email in self.c.emails_do_cadastro(u["id"]):
                self.planos.esquecer(email)
            return Resultado(200, {"plano": self._plano(u)})
        if partes == ["empresas", "pelo-certificado"] and m == "POST":
            # Atalho do "Adicionar empresa": só o A1 e a senha; CNPJ e razão saem do certificado (contas.py).
            d = self._json(corpo)
            try:
                ibge = int(d.get("municipio_ibge") or 0)
            except (TypeError, ValueError):
                raise Erro(422, "municipio_invalido", "código IBGE do município tem 7 dígitos") from None
            r = self.c.adicionar_pelo_certificado(u["id"], self._pfx(d), str(d.get("senha", "")), self._mestra(),
                                                  municipio_ibge=ibge, regime=str(d.get("regime") or ""),
                                                  max_empresas=self._plano(u)["empresas"])
            return Resultado(200 if r["acao"] == "ja_na_conta" else 201, r)
        if partes == ["empresas"] and m == "POST":
            d = self._json(corpo)
            plano = self._plano(u)
            ja_na_conta = re.sub(r"\D", "", str(d.get("cnpj", ""))) in {e["cnpj"] for e in self.c.empresas(u["id"])}
            if not ja_na_conta and plano["empresas"] is not None and len(self.c.empresas(u["id"])) >= plano["empresas"]:
                raise Erro(402, "limite_empresas", f"o plano {plano['nome']} permite {plano['empresas']} empresa(s)")
            try:
                ibge = int(d.get("municipio_ibge", 0))
            except (TypeError, ValueError):
                raise Erro(422, "municipio_invalido", "código IBGE do município tem 7 dígitos") from None
            emp = self.c.cadastrar_empresa(u["id"], str(d.get("cnpj", "")), str(d.get("razao", "")),
                                           ibge, str(d.get("regime", "simples")),
                                           str(d.get("inscricao_municipal") or ""),
                                           str(d.get("regime_especial") or "0"))
            # CNPJ que já está noutra conta: 202, e a conta entra subindo o A1 em /empresas/<empresa_id>/certificado.
            return Resultado(202 if emp.get("pendente") else 201, emp)
        if len(partes) >= 2 and partes[0] == "empresas":
            return self._empresa(m, u, partes[1], partes[2:], corpo)
        if partes == ["chaves"] and m == "POST":
            d = self._json(corpo)
            return Resultado(201, {"chave": self.c.criar_chave(u["id"], str(d.get("nome", "")), str(d.get("empresa_id") or "")),
                                   "empresa_id": str(d.get("empresa_id") or ""), "aviso": "guarde agora: ela não aparece de novo"})
        if partes == ["webhook"] and m == "GET":
            return Resultado(200, self.webhooks.ver(u["id"]))
        if partes == ["webhook"] and m == "PUT":
            return Resultado(200, self.webhooks.definir(u["id"], str(self._json(corpo).get("url", ""))))
        if partes == ["webhook"] and m == "DELETE":
            return Resultado(200, {"apagado": self.webhooks.apagar(u["id"])})
        if partes == ["webhook", "teste"] and m == "POST":
            return Resultado(200, self.webhooks.testar(u["id"]))
        if len(partes) == 2 and partes[0] == "chaves" and m == "DELETE":
            return Resultado(200, {"revogadas": self.c.revogar_chave(u["id"], partes[1])})
        raise Erro(404, "rota_inexistente", "rota da conta não existe")

    def _contador(self, m: str, u: dict, resto: list[str], cab: dict, corpo: bytes) -> Resultado:
        """James Contador (contador.py): conversa (POST), confirmação de ação (POST /confirmar) e estado (GET)."""
        def conta(metodo: str, caminho: str, pedido: dict | None):
            # A ferramenta roda pela mesma porta /conta, com a identidade de quem escreveu (cookie ou chave). O X-Nota
            # vale aqui porque o pedido de fora já passou pela trava de CSRF ao chegar a /conta/contador.
            r = self.tratar(metodo, caminho, "", {**cab, "x-nota": "1"}, json.dumps(pedido).encode() if pedido is not None else b"")
            return r.status, r.corpo
        if resto == [] and m == "GET":
            return Resultado(200, self.contador.estado(u["id"]))
        if resto == [] and m == "POST":
            d = self._json(corpo)
            empresas = [{"id": e["id"], "razao": e["razao"], "cnpj": e["cnpj"], "regime": e["regime"],
                         "simples_hibrido": e.get("ibscbs_regular", False), "certificado": bool(e.get("certificado"))}
                        for e in self.c.empresas(u["id"])]
            contexto = (f"hoje: {time.strftime('%Y-%m-%d')}; servidor emite valor fiscal: {self.emissor.producao}; "
                        f"empresas: {json.dumps(empresas, ensure_ascii=False)}")
            return Resultado(200, self.contador.responder(u["id"], d.get("mensagens"), conta, rtc_nfse.chamar_motor, contexto))
        if resto == ["confirmar"] and m == "POST":
            d = self._json(corpo)
            return Resultado(200, self.contador.confirmar(str(d.get("nome", "")), d.get("args"), conta))
        raise Erro(404, "rota_inexistente", "rota do James Contador não existe")

    def _empresa(self, m: str, u: dict, eid: str, resto: list[str], corpo: bytes) -> Resultado:
        if not re.fullmatch(r"emp_[A-Za-z0-9_-]{1,40}", eid):
            raise Erro(404, "empresa_nao_encontrada", "empresa não encontrada")
        if resto == [] and m == "GET":
            return Resultado(200, self.c.empresa(u["id"], eid))
        if resto == [] and m == "PATCH":  # só os dados fiscais editáveis; o resto do corpo é ignorado
            d = self._json(corpo)
            campos = ("inscricao_municipal", "regime_especial", "ibscbs_regular")
            return Resultado(200, self.c.editar_empresa(u["id"], eid, {k: d[k] for k in campos if k in d}))
        if resto == ["certificado"] and m == "POST":
            d = self._json(corpo)
            # A1 de outro CNPJ no quadro desta empresa vai para a empresa dele; chave restrita a uma loja não cria outra.
            return Resultado(201, self.c.guardar_certificado(u["id"], eid, self._pfx(d), str(d.get("senha", "")),
                                                             self._mestra(), seguir_o_certificado=not u.get("escopo_empresa"),
                                                             max_empresas=self._plano(u)["empresas"]))
        if resto == ["vinculo"] and m == "DELETE":  # sair da empresa sem apagá-la das outras contas
            return Resultado(200, self.c.sair_da_empresa(u["id"], eid))
        if resto == ["certificado"] and m == "DELETE":
            return Resultado(200, {"apagado": self.c.apagar_certificado(u["id"], eid)})
        if resto == ["notas"] and m == "GET":
            return Resultado(200, {"notas": self._com_pdf("nfse", eid, self.emissor.notas(u["id"], eid))})
        if resto == ["notas", "conferir"] and m == "POST":
            return Resultado(200, self.emissor.conferir(u["id"], eid, self._json(corpo)))
        if resto == ["notas"] and m == "POST":
            plano = self._plano(u)
            nota = self.emissor.emitir(u["id"], eid, self._json(corpo), limite_mes=plano["notas_mes"], mestra=self._mestra())
            nota = self._com_pdf("nfse", eid, [nota])[0]
            return Resultado(201 if nota["status"] == "emitida" else 202, nota)
        if len(resto) == 3 and resto[0] == "notas" and resto[2] == "cancelar" and m == "POST":
            d = self._json(corpo)
            return Resultado(200, self.emissor.cancelar(u["id"], eid, resto[1], motivo_codigo=str(d.get("motivo_codigo", "1")),
                                                        motivo=str(d.get("motivo", "")), mestra=self._mestra()))
        if len(resto) == 3 and resto[0] == "notas" and resto[2] == "dps" and m == "GET":
            self.c.empresa(u["id"], eid)
            linha = self.c.bd.execute("select dps_xml, id_dps from notas where id = ? and empresa_id = ?",
                                      (resto[1], eid)).fetchone()
            if not linha or not linha[0]:
                raise Erro(404, "dps_nao_guardada", "esta tentativa não tem a DPS guardada (notas anteriores a 22/11/2026)")
            return Resultado(200, bruto=linha[0].encode(), tipo="application/xml", arquivo=f"{linha[1] or 'dps'}.xml")
        if len(resto) == 3 and resto[0] == "notas" and resto[2] in ("pdf", "pdf.json") and m == "GET":
            self.c.empresa(u["id"], eid)
            linha = self.c.bd.execute("select nfse_xml, chave from notas where id = ? and empresa_id = ? and status = 'emitida'",
                                      (resto[1], eid)).fetchone()
            if not linha or not linha[0]:
                raise Erro(404, "nota_sem_xml", "nota não emitida ou sem o XML da NFS-e")
            if resto[2] == "pdf.json":
                return self._pdf_json("nfse", eid, resto[1], linha[0], linha[1])
            return Resultado(200, bruto=danfse(linha[0], self.env), tipo="application/pdf")
        if resto and resto[0] == "nfe":
            return self._nfe(m, u, eid, resto[1:], corpo)
        raise Erro(404, "rota_inexistente", "rota da empresa não existe")

    def _nfe(self, m: str, u: dict, eid: str, resto: list[str], corpo: bytes) -> Resultado:
        """NF-e de produto: /conta/empresas/<eid>/nfe[/cadastro | /buscar-ie | /entrada-estorno | /<nota>/xml |
        /<nota>/pdf | /<nota>/cancelar | /<nota>/evento]."""
        e = self.emissor_nfe
        if resto == ["cadastro"] and m == "GET":
            return Resultado(200, e.cadastro(u["id"], eid))
        if resto == ["cadastro"] and m == "PUT":
            return Resultado(200, e.salvar_cadastro(u["id"], eid, self._json(corpo)))
        if resto == ["buscar-ie"] and m == "POST":
            return Resultado(200, e.buscar_ie(u["id"], eid, self._mestra()))
        if resto == [] and m == "GET":
            return Resultado(200, {"notas": self._com_pdf("nfe", eid, e.notas(u["id"], eid))})
        if resto == [] and m == "POST":
            plano = self._plano(u)
            nota = e.emitir(u["id"], eid, self._json(corpo), limite_mes=plano["notas_mes"], mestra=self._mestra())
            nota = self._com_pdf("nfe", eid, [nota])[0]
            return Resultado(201 if nota["status"] == "emitida" else 202, nota)
        if resto == ["entrada-estorno"] and m == "POST":
            d = self._json(corpo)
            if str(d.get("ambiente") or "") == "producao" and d.get("confirmar") is not True:
                raise Erro(422, "confirmacao_necessaria", "a NF-e de entrada em produção tem valor fiscal: mande confirmar=true")
            nota = e.entrada_estorno(u["id"], eid, chave_referenciada=str(d.get("chave_referenciada") or ""),
                                     cfop=str(d.get("cfop") or ""), natureza=str(d.get("natureza") or ""),
                                     ambiente=str(d.get("ambiente") or "teste"), finalidade=str(d.get("finalidade") or "1"),
                                     limite_mes=self._plano(u)["notas_mes"], mestra=self._mestra())
            nota = self._com_pdf("nfe", eid, [nota])[0]
            return Resultado(201 if nota["status"] == "emitida" else 202, nota)
        if len(resto) == 2 and resto[1] == "cancelar" and m == "POST":
            d = self._json(corpo)
            if d.get("confirmar") is not True:
                raise Erro(422, "confirmacao_necessaria", "cancelar a NF-e vai à SEFAZ e não tem volta: mande confirmar=true")
            return Resultado(200, e.cancelar(u["id"], eid, resto[0], justificativa=str(d.get("justificativa", "")),
                                             mestra=self._mestra()))
        if len(resto) == 2 and resto[1] == "evento" and m == "GET":
            self.c.empresa(u["id"], eid)
            linha = self.c.bd.execute("select chave, evento_xml from nfe_notas where id = ? and empresa_id = ?",
                                      (resto[0], eid)).fetchone()
            if not linha or not linha[1]:
                raise Erro(404, "evento_indisponivel", "esta nota não tem o XML do cancelamento guardado aqui")
            return Resultado(200, bruto=linha[1].encode(), tipo="application/xml", arquivo=f"{linha[0]}-cancelamento.xml")
        if len(resto) == 2 and resto[1] in ("xml", "pdf", "pdf.json") and m == "GET":
            chave, xml = e.xml(u["id"], eid, resto[0])
            if resto[1] == "pdf.json":
                return self._pdf_json("nfe", eid, resto[0], xml, chave)
            if resto[1] == "xml":
                return Resultado(200, bruto=xml.encode(), tipo="application/xml", arquivo=f"{chave}-nfe.xml")
            return Resultado(200, bruto=danfe(xml), tipo="application/pdf", arquivo=f"{chave}-danfe.pdf")
        raise Erro(404, "rota_inexistente", "rota da NF-e não existe")
