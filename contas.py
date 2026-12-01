"""Contas, empresas, certificado guardado e uso do mês (SQLite, só biblioteca padrão + o cofre).

Regras que o banco impõe sozinho (e os testes cobram):
  - uma pessoa entra só com e-mail VERIFICADO pelo Google (quem decide isso é o oauth.py);
  - uma empresa (CNPJ) é UMA linha (a numeração da DPS/NF-e é por empresa e não pode repetir na Receita), mas pode estar
    em N contas pela tabela `empresa_usuarios` (ordem do Thiago, 30/11: "seja água"); quem entra numa empresa que já
    existe prova com o certificado A1 daquele CNPJ, não só digitando o número (as notas têm dados de tomador);
  - vários logins do Google podem ser um cadastro só nosso (`cadastros`, `usuarios.cadastro_id`): é a mesma pessoa, então
    enxergam as empresas uns dos outros e o plano pago num e-mail vale para todos;
  - certificado só entra depois de conferido (certificado.ler) e só cifrado (cofre.guardar);
  - apagar o certificado apaga as três colunas cifradas: a inversa é real, não um "desativado".
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import bd_serial
import certificado
import cofre

ESQUEMA = """
create table if not exists usuarios (
  id text primary key, google_sub text unique not null, email text not null, nome text not null default '',
  criado text not null);
create table if not exists empresas (
  id text primary key, usuario_id text not null references usuarios(id), cnpj text unique not null,
  razao text not null, municipio_ibge integer not null, regime text not null default 'simples',
  criado text not null, inscricao_municipal text not null default '', regime_especial text not null default '0');
create table if not exists certificados (
  empresa_id text primary key references empresas(id) on delete cascade,
  chave_embrulhada blob not null, pfx_cifrado blob not null, senha_cifrada blob not null,
  titular text not null, valido_ate text not null, guardado text not null);
create table if not exists chaves (
  hash text primary key, usuario_id text not null references usuarios(id) on delete cascade, nome text not null,
  prefixo text not null, criada text not null);
create table if not exists empresa_usuarios (
  empresa_id text not null references empresas(id) on delete cascade,
  usuario_id text not null references usuarios(id) on delete cascade, criado text not null,
  primary key (empresa_id, usuario_id));
create table if not exists cadastros (id text primary key, nome text not null default '', criado text not null);
create table if not exists uso (
  empresa_id text not null references empresas(id) on delete cascade, mes text not null, notas integer not null default 0,
  primary key (empresa_id, mes));
"""
# Colunas que nasceram depois do banco de produção: `create table if not exists` não as acrescenta num banco que já
# existe, então cada uma entra por `alter table` na abertura, só se faltar (idempotente, sem perder linha).
COLUNAS_NOVAS = {"empresas": [("inscricao_municipal", "text not null default ''"),
                              ("regime_especial", "text not null default '0'"),
                              # Simples híbrido (LC 214/2025, art. 41): optante do Simples que recolhe CBS e IBS pelo
                              # regime regular. Pedido do Beto (27/11): ver valor e percentual de CBS/IBS em toda nota.
                              ("ibscbs_regular", "integer not null default 0")],
                 # Chave restrita a uma empresa (22/11): a plataforma entrega a cada loja uma chave que só mexe nela.
                 "chaves": [("empresa_id", "text not null default ''")],
                 # Cadastro nosso que junta logins da mesma pessoa (30/11). Vazio = o login é o próprio cadastro.
                 "usuarios": [("cadastro_id", "text not null default ''")]}
# TSRegEspTrib do XSD 1.01 da NFS-e nacional (nfelib 3.3.0, nfse/schemas/v1_0/tiposSimples_v1.01.xsd).
REGIMES_ESPECIAIS = {"0": "Nenhum", "1": "Ato Cooperado (Cooperativa)", "2": "Estimativa", "3": "Microempresa Municipal",
                     "4": "Notário ou Registrador", "5": "Profissional Autônomo", "6": "Sociedade de Profissionais",
                     "9": "Outros"}
SESSAO_SEGUNDOS = 14 * 24 * 3600


class Erro(Exception):
    def __init__(self, status: int, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.status, self.codigo, self.mensagem = status, codigo, mensagem


PREFIXO_SERVICO = "servico:"  # `google_sub` de conta de serviço: o Google nunca emite um sub assim (são só dígitos)


def _agora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def mes_atual() -> str:
    """A cota vira à meia-noite de Brasília, não à do servidor (que roda em UTC)."""
    return dt.datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m")


def _inscricao_municipal(valor: object) -> str:
    """IM do prestador (TSInscMun: 1 a 15 caracteres). Pontuação de máscara sai; o resto tem de ser letra ou dígito."""
    im = re.sub(r"[.\-/\s]", "", str(valor or ""))
    if im and not re.fullmatch(r"[A-Za-z0-9]{1,15}", im):
        raise Erro(422, "inscricao_municipal_invalida", "inscrição municipal tem de 1 a 15 letras ou dígitos")
    return im


def _regime_especial(valor: object) -> str:
    v = str(valor if valor is not None else "0").strip() or "0"
    if v not in REGIMES_ESPECIAIS:
        raise Erro(422, "regime_especial_invalido",
                   "regime especial é " + ", ".join(f"{k} ({n})" for k, n in REGIMES_ESPECIAIS.items()))
    return v


def _id(prefixo: str) -> str:
    return f"{prefixo}_{secrets.token_urlsafe(12)}"


def _exigir_icp(pfx: bytes, senha: str) -> None:
    """Entrar numa empresa que já está noutra conta pede A1 com cadeia ICP-Brasil. Sem isto, um .pfx autoassinado com o
    CNPJ alheio abria a empresa (notas e dados dos tomadores) e trocava o certificado dela (medido em 30/11/2026)."""
    if not certificado.cadeia_icp(pfx, senha):
        raise Erro(422, "certificado_sem_icp", "não conseguimos confirmar que esse certificado foi emitido pela "
                                               "ICP-Brasil. Envie o arquivo .pfx original da certificadora ou fale "
                                               "com o suporte.")


class Contas:
    def __init__(self, caminho: str | Path, segredo_sessao: bytes):
        if len(segredo_sessao) < 32:
            raise ValueError("segredo de sessão com menos de 32 bytes")
        self.segredo = segredo_sessao
        self.trava = threading.Lock()
        # Uma conexão para todas as threads do servidor, serializada (ver bd_serial: sem isso, InterfaceError em produção).
        self.bd = bd_serial.conectar(str(caminho), isolation_level=None)
        self.bd.row_factory = sqlite3.Row
        self.bd.execute("pragma foreign_keys = on")
        self.bd.execute("pragma journal_mode = wal")
        self.bd.executescript(ESQUEMA)
        self._migrar()

    def _migrar(self) -> None:
        for tabela, colunas in COLUNAS_NOVAS.items():
            tem = {r["name"] for r in self.bd.execute(f"pragma table_info({tabela})")}
            for nome, tipo in colunas:
                if nome not in tem:
                    self.bd.execute(f"alter table {tabela} add column {nome} {tipo}")
        # Antes de 30/11 o dono da empresa era só `empresas.usuario_id`; ele vira o primeiro vínculo (idempotente). A
        # coluna fica como "quem cadastrou primeiro", mas quem decide acesso é só `empresa_usuarios`.
        self.bd.execute("insert or ignore into empresa_usuarios (empresa_id, usuario_id, criado) "
                        "select id, usuario_id, criado from empresas")

    # ------------------------------------------------------------------ sessão

    def emitir_sessao(self, usuario_id: str, agora: float | None = None) -> str:
        corpo = base64.urlsafe_b64encode(json.dumps({"u": usuario_id, "e": int((agora or time.time()) + SESSAO_SEGUNDOS)}).encode()).decode()
        assinatura = hmac.new(self.segredo, corpo.encode(), hashlib.sha256).hexdigest()
        return f"{corpo}.{assinatura}"

    def usuario_da_sessao(self, token: str, agora: float | None = None) -> dict | None:
        corpo, _, assinatura = (token or "").rpartition(".")
        esperado = hmac.new(self.segredo, corpo.encode(), hashlib.sha256).hexdigest()
        if not corpo or not hmac.compare_digest(assinatura, esperado):
            return None
        try:
            dados = json.loads(base64.urlsafe_b64decode(corpo))
        except ValueError:
            return None
        if dados.get("e", 0) < (agora or time.time()):
            return None
        return self.usuario(dados.get("u", ""))

    # ---------------------------------------------------------------- usuários

    def entrar_google(self, ident: dict) -> dict:
        if not ident.get("verificado") or not ident.get("email") or not ident.get("sub"):
            raise Erro(403, "email_nao_verificado", "a conta Google precisa ter o e-mail verificado")
        # Conta de serviço (outro produto da casa) nunca é alcançável por um login: o `sub` dela vive noutro espaço.
        if str(ident["sub"]).startswith(PREFIXO_SERVICO):
            raise Erro(403, "conta_de_servico", "essa conta é de serviço e não entra pelo Google")
        with self.trava:
            linha = self.bd.execute("select * from usuarios where google_sub = ?", (ident["sub"],)).fetchone()
            if linha:
                self.bd.execute("update usuarios set email = ?, nome = ? where id = ?", (ident["email"], ident.get("nome", ""), linha["id"]))
                return self.usuario(linha["id"])
            uid = _id("usu")
            self.bd.execute("insert into usuarios (id, google_sub, email, nome, criado) values (?, ?, ?, ?, ?)", (uid, ident["sub"], ident["email"], ident.get("nome", ""), _agora()))
            return self.usuario(uid)

    def conta_de_servico(self, nome: str) -> dict:
        """Conta de um produto da casa que chama a Nota Aberta pela ponte interna (ex.: james-negocio). Não tem login: só
        chaves de API, criadas por quem administra (conta_servico.py). Idempotente: o mesmo nome devolve a mesma conta."""
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", nome or ""):
            raise Erro(422, "nome_invalido", "nome do serviço: minúsculas, dígitos e hífen")
        sub = PREFIXO_SERVICO + nome
        with self.trava:
            linha = self.bd.execute("select id from usuarios where google_sub = ?", (sub,)).fetchone()
            if linha:
                return self.usuario(linha["id"])
            uid = _id("usu")
            self.bd.execute("insert into usuarios (id, google_sub, email, nome, criado) values (?, ?, ?, ?, ?)",
                            (uid, sub, f"{nome}@servico.genesisinnovation.io", f"Serviço {nome}", _agora()))
            return self.usuario(uid)

    def servicos(self) -> list[dict]:
        rs = self.bd.execute("select id, google_sub, criado from usuarios where google_sub like ? order by criado",
                             (PREFIXO_SERVICO + "%",)).fetchall()
        return [{"id": r["id"], "nome": r["google_sub"][len(PREFIXO_SERVICO):], "criado": r["criado"],
                 "chaves": len(self.chaves(r["id"]))} for r in rs]

    def usuario(self, uid: str) -> dict | None:
        linha = self.bd.execute("select id, email, nome, criado from usuarios where id = ?", (uid,)).fetchone()
        return dict(linha) if linha else None

    # --------------------------------------------------------------- cadastros

    def logins(self, usuario_id: str) -> list[str]:
        """Ids dos logins do mesmo cadastro (sempre inclui o próprio)."""
        linha = self.bd.execute("select cadastro_id from usuarios where id = ?", (usuario_id,)).fetchone()
        if not linha or not linha["cadastro_id"]:
            return [usuario_id]
        return [r["id"] for r in self.bd.execute("select id from usuarios where cadastro_id = ? order by criado",
                                                 (linha["cadastro_id"],))]

    def cadastro_de(self, usuario_id: str) -> list[dict]:
        """Os logins (id, e-mail, nome) do cadastro deste usuário."""
        return [u for u in (self.usuario(i) for i in self.logins(usuario_id)) if u]

    def emails_do_cadastro(self, usuario_id: str) -> list[str]:
        return [u["email"] for u in self.cadastro_de(usuario_id)]

    def vincular_cadastro(self, usuario_a: str, usuario_b: str) -> dict:
        """Põe os dois logins (e quem já estiver com eles) num cadastro só. Idempotente; operação nossa, sem tela."""
        if usuario_a == usuario_b:
            raise Erro(422, "mesmo_usuario", "informe dois logins diferentes")
        with self.trava:
            linhas = {r["id"]: r["cadastro_id"] for r in self.bd.execute(
                "select id, cadastro_id from usuarios where id in (?, ?)", (usuario_a, usuario_b))}
            if len(linhas) != 2:
                raise Erro(404, "usuario_nao_encontrado", "um dos logins não existe")
            alvo = linhas[usuario_a] or linhas[usuario_b] or _id("cad")
            self.bd.execute("insert or ignore into cadastros (id, criado) values (?, ?)", (alvo, _agora()))
            for uid, cad in linhas.items():
                if cad and cad != alvo:  # junta o outro cadastro inteiro, não só este login
                    self.bd.execute("update usuarios set cadastro_id = ? where cadastro_id = ?", (alvo, cad))
                    self.bd.execute("delete from cadastros where id = ?", (cad,))
                self.bd.execute("update usuarios set cadastro_id = ? where id = ?", (alvo, uid))
        return {"cadastro_id": alvo, "logins": self.cadastro_de(usuario_a)}

    def separar_cadastro(self, usuario_id: str) -> dict:
        """Inversa de vincular_cadastro: o login volta a ser um cadastro sozinho (os vínculos diretos dele ficam)."""
        with self.trava:
            if self.bd.execute("update usuarios set cadastro_id = '' where id = ?", (usuario_id,)).rowcount != 1:
                raise Erro(404, "usuario_nao_encontrado", "login não existe")
            self.bd.execute("delete from cadastros where id not in (select cadastro_id from usuarios)")
        return {"logins": self.cadastro_de(usuario_id)}

    def vincular_empresa(self, usuario_id: str, empresa_id: str) -> dict:
        """Operação nossa (suporte), sem certificado: dá a este login o vínculo com a empresa. Volta: sair_da_empresa."""
        with self.trava:
            if not self.usuario(usuario_id) or not self.bd.execute("select 1 from empresas where id = ?",
                                                                    (empresa_id,)).fetchone():
                raise Erro(404, "nao_encontrado", "login ou empresa não existe")
            self.bd.execute("insert or ignore into empresa_usuarios (empresa_id, usuario_id, criado) values (?, ?, ?)",
                            (empresa_id, usuario_id, _agora()))
        return {"empresa_id": empresa_id, "usuarios": self.usuarios_da_empresa(empresa_id)}

    # ------------------------------------------------------------ chaves de API

    def criar_chave(self, usuario_id: str, nome: str, empresa_id: str = "") -> str:
        """O valor aparece UMA vez; o banco guarda só o SHA-256 (vazar o banco não vaza a chave).
        Com `empresa_id`, a chave só enxerga e mexe naquela empresa (e precisa ser empresa desta conta)."""
        if empresa_id:
            self.empresa(usuario_id, empresa_id)  # 404 se não for desta conta
        token = "na_" + secrets.token_urlsafe(32)
        with self.trava:
            self.bd.execute("insert into chaves (hash, usuario_id, nome, prefixo, criada, empresa_id) values (?, ?, ?, ?, ?, ?)",
                            (hashlib.sha256(token.encode()).hexdigest(), usuario_id, (nome or "chave")[:60], token[:12],
                             _agora(), empresa_id or ""))
        return token

    def usuario_da_chave(self, token: str) -> dict | None:
        if not (token or "").startswith("na_"):
            return None
        linha = self.bd.execute("select usuario_id, empresa_id from chaves where hash = ?",
                                (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not linha:
            return None
        u = self.usuario(linha["usuario_id"])
        return u | {"escopo_empresa": linha["empresa_id"]} if u else None

    def servico_da_chave(self, token: str) -> str | None:
        """Id da conta de serviço dona desta chave; None para chave de cliente, revogada ou inválida (teto por IP)."""
        if not (token or "").startswith("na_"):
            return None
        linha = self.bd.execute("select u.id from chaves k join usuarios u on u.id = k.usuario_id "
                                "where k.hash = ? and u.google_sub like ?",
                                (hashlib.sha256(token.encode()).hexdigest(), PREFIXO_SERVICO + "%")).fetchone()
        return linha["id"] if linha else None

    def chaves(self, usuario_id: str) -> list[dict]:
        return [dict(r) for r in self.bd.execute("select prefixo, nome, criada, empresa_id from chaves where usuario_id = ? order by criada",
                                                 (usuario_id,))]

    def revogar_chave(self, usuario_id: str, prefixo: str) -> int:
        with self.trava:
            return self.bd.execute("delete from chaves where usuario_id = ? and prefixo = ?", (usuario_id, prefixo)).rowcount

    # ---------------------------------------------------------------- empresas

    def cadastrar_empresa(self, usuario_id: str, cnpj: str, razao: str, municipio_ibge: int, regime: str = "simples",
                          inscricao_municipal: str = "", regime_especial: str = "0") -> dict:
        cnpj = certificado.so_digitos(cnpj)
        if len(cnpj) != 14:
            raise Erro(422, "cnpj_invalido", "CNPJ precisa ter 14 dígitos")
        if not (razao or "").strip():
            raise Erro(422, "razao_vazia", "informe a razão social")
        if not (1_000_000 <= int(municipio_ibge) <= 9_999_999):
            raise Erro(422, "municipio_invalido", "código IBGE do município tem 7 dígitos")
        if regime not in ("simples", "mei", "normal"):
            raise Erro(422, "regime_invalido", "regime é simples, mei ou normal")
        im, esp = _inscricao_municipal(inscricao_municipal), _regime_especial(regime_especial)
        with self.trava:
            existe = self.bd.execute("select id from empresas where cnpj = ?", (cnpj,)).fetchone()
            if existe and self._tem_acesso(usuario_id, existe["id"]):
                linha = self.bd.execute("select municipio_ibge from empresas where id = ?", (existe["id"],)).fetchone()
                if linha["municipio_ibge"]:
                    raise Erro(409, "cnpj_ja_cadastrado", "esse CNPJ já está na sua conta")
                # Nasceu do certificado sem município: o mesmo formulário completa (o certificado guardado fica).
                self.bd.execute("update empresas set razao = ?, municipio_ibge = ?, regime = ?, inscricao_municipal = ?, "
                                "regime_especial = ? where id = ?",
                                (razao.strip(), int(municipio_ibge), regime, im, esp, existe["id"]))
                eid = existe["id"]
            elif existe:
                # Não é erro: a empresa é uma só e pode estar em várias contas. O vínculo nasce quando esta conta sobe o
                # A1 do CNPJ (guardar_certificado); até lá ela não vê nada da empresa além deste id.
                return {"pendente": True, "codigo": "confirme_com_certificado", "empresa_id": existe["id"], "cnpj": cnpj,
                        "mensagem": "Essa empresa já usa a Nota Aberta em outra conta. Envie o certificado A1 dela para "
                                    "entrar também."}
            else:
                eid = _id("emp")
                self.bd.execute("insert into empresas (id, usuario_id, cnpj, razao, municipio_ibge, regime, criado, "
                                "inscricao_municipal, regime_especial) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (eid, usuario_id, cnpj, razao.strip(), int(municipio_ibge), regime, _agora(), im, esp))
                self.bd.execute("insert into empresa_usuarios (empresa_id, usuario_id, criado) values (?, ?, ?)",
                                (eid, usuario_id, _agora()))
        return self.empresa(usuario_id, eid)

    def _tem_acesso(self, usuario_id: str, empresa_id: str) -> bool:
        """Acesso = vínculo deste login ou de outro login do mesmo cadastro. É a única regra de quem vê a empresa."""
        logins = self.logins(usuario_id)
        return self.bd.execute(f"select 1 from empresa_usuarios where empresa_id = ? and usuario_id in "
                               f"({','.join('?' * len(logins))})", (empresa_id, *logins)).fetchone() is not None

    def usuarios_da_empresa(self, empresa_id: str) -> list[str]:
        return [r["usuario_id"] for r in self.bd.execute(
            "select usuario_id from empresa_usuarios where empresa_id = ? order by criado", (empresa_id,))]

    def sair_da_empresa(self, usuario_id: str, empresa_id: str) -> dict:
        """Tira o vínculo desta conta (e as chaves dela restritas à empresa) sem apagar a empresa dos outros. A última
        conta não sai: a empresa ficaria órfã com notas e numeração; apagar empresa é outra conversa."""
        self.empresa(usuario_id, empresa_id)
        with self.trava:
            if not self.bd.execute("select 1 from empresa_usuarios where empresa_id = ? and usuario_id = ?",
                                   (empresa_id, usuario_id)).fetchone():
                raise Erro(409, "vinculo_do_cadastro", "o acesso vem de outro login do seu cadastro; saia por ele")
            outros = self.bd.execute("select count(*) from empresa_usuarios where empresa_id = ? and usuario_id <> ?",
                                     (empresa_id, usuario_id)).fetchone()[0]
            if not outros:
                raise Erro(409, "unica_conta", "esta é a única conta da empresa; ela não pode ficar sem ninguém")
            self.bd.execute("delete from empresa_usuarios where empresa_id = ? and usuario_id = ?", (empresa_id, usuario_id))
            self.bd.execute("delete from chaves where usuario_id = ? and empresa_id = ?", (usuario_id, empresa_id))
        return {"saiu": True}

    def editar_empresa(self, usuario_id: str, empresa_id: str, dados: dict) -> dict:
        """Só os campos da lista mudam; CNPJ, município e regime do Simples ficam como cadastrados."""
        self.empresa(usuario_id, empresa_id)
        novos = {}
        if "inscricao_municipal" in dados:
            novos["inscricao_municipal"] = _inscricao_municipal(dados["inscricao_municipal"])
        if "regime_especial" in dados:
            novos["regime_especial"] = _regime_especial(dados["regime_especial"])
        if "ibscbs_regular" in dados:
            if not isinstance(dados["ibscbs_regular"], bool):
                raise Erro(422, "ibscbs_regular_invalido", "ibscbs_regular é true (Simples híbrido) ou false")
            emp = self.empresa(usuario_id, empresa_id)
            if dados["ibscbs_regular"] and emp["regime"] != "simples":
                raise Erro(422, "ibscbs_regular_invalido",
                           "Simples híbrido (CBS e IBS pelo regime regular) é opção de ME/EPP do Simples Nacional")
            novos["ibscbs_regular"] = int(dados["ibscbs_regular"])
        if novos:
            with self.trava:
                self.bd.execute(f"update empresas set {', '.join(k + ' = ?' for k in novos)} where id = ?",
                                (*novos.values(), empresa_id))
        return self.empresa(usuario_id, empresa_id)

    def empresas(self, usuario_id: str) -> list[dict]:
        logins = self.logins(usuario_id)
        linhas = self.bd.execute(f"select distinct e.id, e.criado from empresas e join empresa_usuarios v "
                                 f"on v.empresa_id = e.id where v.usuario_id in ({','.join('?' * len(logins))}) "
                                 f"order by e.criado", logins).fetchall()
        return [self.empresa(usuario_id, l["id"]) for l in linhas]

    def empresa(self, usuario_id: str, empresa_id: str) -> dict:
        """Só devolve empresa com vínculo (deste login ou do cadastro dele): sem vínculo é 404, não 403."""
        e = self.bd.execute("select * from empresas where id = ?", (empresa_id,)).fetchone()
        if not e or not self._tem_acesso(usuario_id, empresa_id):
            raise Erro(404, "empresa_nao_encontrada", "empresa não encontrada")
        c = self.bd.execute("select titular, valido_ate, guardado from certificados where empresa_id = ?", (empresa_id,)).fetchone()
        mes = mes_atual()
        u = self.bd.execute("select notas from uso where empresa_id = ? and mes = ?", (empresa_id, mes)).fetchone()
        return {"id": e["id"], "cnpj": e["cnpj"], "razao": e["razao"], "municipio_ibge": e["municipio_ibge"], "regime": e["regime"],
                "inscricao_municipal": e["inscricao_municipal"], "regime_especial": e["regime_especial"],
                "ibscbs_regular": bool(e["ibscbs_regular"]),
                "certificado": dict(c) if c else None, "notas_no_mes": u["notas"] if u else 0}

    # ------------------------------------------------------------ certificado

    def guardar_certificado(self, usuario_id: str, empresa_id: str, pfx: bytes, senha: str, mestra: bytes, *,
                            seguir_o_certificado: bool = True, max_empresas: int | None = None) -> dict:
        """Qualquer conta vinculada sobe ou troca o A1 (o último vale para todas). Conta SEM vínculo também pode, e é
        assim que entra numa empresa que já existe: ter o A1 válido daquele CNPJ é a prova; sem ele, segue sem acesso.

        Certificado válido de OUTRO CNPJ subido no quadro de uma empresa desta conta (caso real de 30/11: a contadora
        subiu o A1 da MARIA no quadro da R CUNHA) não é erro: o certificado vai para a empresa dele
        (adicionar_pelo_certificado), nunca para esta. `seguir_o_certificado=False` (chave restrita a uma empresa)
        mantém a recusa."""
        if self._tem_acesso(usuario_id, empresa_id):
            emp, entrando = self.empresa(usuario_id, empresa_id), False
        else:
            linha = self.bd.execute("select cnpj from empresas where id = ?", (empresa_id,)).fetchone()
            if not linha or not self.usuario(usuario_id):
                raise Erro(404, "empresa_nao_encontrada", "empresa não encontrada")
            emp, entrando = {"cnpj": linha["cnpj"]}, True
        try:
            info = certificado.ler(pfx, senha, cnpj_esperado=None if (seguir_o_certificado and not entrando) else emp["cnpj"])
        except certificado.CertificadoRecusado as e:
            if entrando:  # quem ainda não está na empresa não recebe o CNPJ dela de volta na mensagem
                raise Erro(422, "certificado_recusado", "esse certificado não abre ou não é o A1 válido desta empresa") from None
            raise Erro(422, "certificado_recusado", str(e)) from None
        if info["cnpj"] != emp["cnpj"]:
            return self.adicionar_pelo_certificado(usuario_id, pfx, senha, mestra, max_empresas=max_empresas, _info=info)
        if entrando:
            _exigir_icp(pfx, senha)
        self._gravar_certificado(usuario_id, empresa_id, pfx, senha, mestra, info, vincular=entrando)
        return {"titular": info["titular"], "valido_ate": info["valido_ate"], "dias_restantes": info["dias_restantes"]}

    def _gravar_certificado(self, usuario_id: str, empresa_id: str, pfx: bytes, senha: str, mestra: bytes, info: dict,
                            *, vincular: bool) -> None:
        colunas = cofre.guardar(empresa_id, pfx, senha, mestra)
        with self.trava:
            if vincular:
                self.bd.execute("insert or ignore into empresa_usuarios (empresa_id, usuario_id, criado) values (?, ?, ?)",
                                (empresa_id, usuario_id, _agora()))
            self.bd.execute("insert or replace into certificados values (?, ?, ?, ?, ?, ?, ?)",
                            (empresa_id, colunas["chave_embrulhada"], colunas["pfx_cifrado"], colunas["senha_cifrada"],
                             info["titular"], info["valido_ate"], _agora()))

    def adicionar_pelo_certificado(self, usuario_id: str, pfx: bytes, senha: str, mestra: bytes, *,
                                   municipio_ibge: int = 0, regime: str = "", max_empresas: int | None = None,
                                   _info: dict | None = None) -> dict:
        """A empresa sai do certificado (pedido do Thiago, 30/11: o A1 é o jeito mais fácil de adicionar empresa).
        CNPJ já nesta conta: guarda nele. CNPJ noutra conta: o A1 válido é a prova, cria o vínculo e guarda. CNPJ novo:
        cria a empresa (razão pelo titular do certificado) e guarda. Sem município, a empresa nasce com 0 e a resposta
        pede só ele; o certificado já fica guardado, ninguém precisa subir de novo."""
        if not self.usuario(usuario_id):
            raise Erro(404, "usuario_nao_encontrado", "login não existe")
        if _info is None:
            try:
                _info = certificado.ler(pfx, senha, cnpj_esperado=None)
            except certificado.CertificadoRecusado as e:
                raise Erro(422, "certificado_recusado", str(e)) from None
        cnpj, razao = _info["cnpj"], certificado.razao_do_titular(_info["titular"]) or _info["cnpj"]
        mun = int(municipio_ibge or 0)
        if mun and not (1_000_000 <= mun <= 9_999_999):
            raise Erro(422, "municipio_invalido", "código IBGE do município tem 7 dígitos")
        regime = regime or "simples"
        if regime not in ("simples", "mei", "normal"):
            raise Erro(422, "regime_invalido", "regime é simples, mei ou normal")
        existe = self.bd.execute("select id from empresas where cnpj = ?", (cnpj,)).fetchone()
        acao = "ja_na_conta" if existe and self._tem_acesso(usuario_id, existe["id"]) else ("vinculada" if existe else "criada")
        if acao == "vinculada":
            _exigir_icp(pfx, senha)
        if acao != "ja_na_conta" and max_empresas is not None and len(self.empresas(usuario_id)) >= max_empresas:
            raise Erro(402, "limite_empresas", f"esse certificado é da {razao}, e o seu plano permite {max_empresas} "
                                               "empresa(s). Mude de plano para adicionar esta.")
        if acao == "criada":
            eid = _id("emp")
            with self.trava:
                self.bd.execute("insert into empresas (id, usuario_id, cnpj, razao, municipio_ibge, regime, criado) "
                                "values (?, ?, ?, ?, ?, ?, ?)", (eid, usuario_id, cnpj, razao, mun, regime, _agora()))
                self.bd.execute("insert into empresa_usuarios (empresa_id, usuario_id, criado) values (?, ?, ?)",
                                (eid, usuario_id, _agora()))
        else:
            eid = existe["id"]
        self._gravar_certificado(usuario_id, eid, pfx, senha, mestra, _info, vincular=acao == "vinculada")
        emp = self.empresa(usuario_id, eid)
        frase = {"criada": "adicionamos essa empresa e guardamos o certificado nela.",
                 "vinculada": "ela já usava a Nota Aberta e agora está na sua conta, com o certificado guardado.",
                 "ja_na_conta": "ela já está na sua conta e guardamos o certificado nela."}[acao]
        falta = [] if emp["municipio_ibge"] else ["municipio_ibge"]
        mensagem = f"Esse certificado é da {razao}: {frase}"
        if falta:
            mensagem += " Falta só escolher o município dela para emitir."
        return {"acao": acao, "empresa_id": eid, "empresa": emp, "falta": falta, "mensagem": mensagem,
                "titular": _info["titular"], "valido_ate": _info["valido_ate"], "dias_restantes": _info["dias_restantes"]}

    def abrir_certificado(self, usuario_id: str, empresa_id: str, mestra: bytes) -> tuple[bytes, str]:
        if not self.empresa(usuario_id, empresa_id)["municipio_ibge"]:  # empresa que nasceu do certificado sem município
            raise Erro(409, "falta_municipio", "falta o município da empresa: escolha em Adicionar empresa antes de emitir")
        r = self.bd.execute("select chave_embrulhada, pfx_cifrado, senha_cifrada from certificados where empresa_id = ?",
                            (empresa_id,)).fetchone()
        if not r:
            raise Erro(409, "sem_certificado", "suba o certificado A1 da empresa antes de emitir")
        return cofre.abrir(empresa_id, dict(r), mestra)

    def apagar_certificado(self, usuario_id: str, empresa_id: str) -> bool:
        self.empresa(usuario_id, empresa_id)
        with self.trava:
            return self.bd.execute("delete from certificados where empresa_id = ?", (empresa_id,)).rowcount == 1

    # -------------------------------------------------------------------- uso

    def consumir_nota(self, empresa_id: str, limite: int | None, mes: str | None = None) -> int:
        """Reserva uma nota da cota do mês de forma atômica; acima do limite recusa sem gastar."""
        mes = mes or mes_atual()
        with self.trava:
            self.bd.execute("insert or ignore into uso values (?, ?, 0)", (empresa_id, mes))
            if limite is None:  # plano sem teto de notas (null no planos.json): só conta o uso
                self.bd.execute("update uso set notas = notas + 1 where empresa_id = ? and mes = ?", (empresa_id, mes))
                return self.bd.execute("select notas from uso where empresa_id = ? and mes = ?", (empresa_id, mes)).fetchone()["notas"]
            cur = self.bd.execute("update uso set notas = notas + 1 where empresa_id = ? and mes = ? and notas < ?",
                                  (empresa_id, mes, limite))
            if cur.rowcount != 1:
                raise Erro(402, "cota_esgotada", f"a cota de {limite} notas do mês acabou; escolha um plano maior")
            return self.bd.execute("select notas from uso where empresa_id = ? and mes = ?", (empresa_id, mes)).fetchone()["notas"]

    def devolver_nota(self, empresa_id: str, mes: str | None = None) -> None:
        """Nota recusada pela Receita não conta na cota."""
        mes = mes or mes_atual()
        with self.trava:
            self.bd.execute("update uso set notas = max(notas - 1, 0) where empresa_id = ? and mes = ?", (empresa_id, mes))
