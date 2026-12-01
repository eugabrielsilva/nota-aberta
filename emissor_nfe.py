"""NF-e de produto por empresa: cadastro fiscal (IE, endereço, série), numeração, emissão e as salvaguardas contra nota
dupla ou número queimado. A NF-e em si (XML, assinatura, SEFAZ da UF) é o `nfe.py`.

Salvaguardas (as mesmas da NFS-e, no vocabulário da NF-e):
  - `ref` de quem chama: o mesmo ref devolve a mesma nota, nunca uma segunda;
  - a chave e o XML assinado ficam gravados ANTES do envio; sem resposta da SEFAZ a nota fica DESCONHECIDA e a próxima
    chamada consulta a chave: autorizada vira emitida, "não consta" (217) reenvia o MESMO XML, nunca um número novo;
  - número já usado por outra nota do CNPJ (539, ex.: a série do Bling) pula para o seguinte, no máximo 5 vezes;
  - denegada (110, 301, 302) gasta o número e não reenvia; recusada devolve o número se ele foi o último reservado e
    devolve a cota do mês.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import sys
from decimal import Decimal

from cryptography.hazmat.primitives.serialization import pkcs12

import nfe
from contas import Contas, Erro, _agora, mes_atual

ESQUEMA = """
create table if not exists nfe_cadastro (
  empresa_id text primary key references empresas(id) on delete cascade, dados text not null, atualizada text not null);
create table if not exists nfe_numeracao (
  empresa_id text not null references empresas(id) on delete cascade, producao integer not null, serie integer not null,
  ultimo integer not null, primary key (empresa_id, producao, serie));
create table if not exists nfe_notas (
  id text primary key, empresa_id text not null references empresas(id) on delete cascade, ref text not null,
  status text not null, pedido text not null, producao integer not null, serie integer not null, numero integer not null,
  chave text not null default '', xml_assinado text not null default '', xml text not null default '',
  protocolo text not null default '', erros text not null default '[]', mes text not null, criada text not null,
  atualizada text not null, unique (empresa_id, ref));
"""
# O procEventoNFe do cancelamento (27/11): coluna acrescentada em banco que já existe (o sqlite não tem "add column if
# not exists"; `_migrar` confere antes). Volta: a coluna fica vazia e nada a lê fora do cancelamento.
COLUNAS_NOVAS = {"evento_xml": "text not null default ''"}
CADASTRO = ("ie", "fantasia", "logradouro", "numero", "complemento", "bairro", "cep", "municipio", "uf", "telefone",
            "serie_teste", "serie_producao")
NAO_CONSTA = "217"
DUPLICIDADE_OUTRA = "539"  # número já usado por outra NF-e do CNPJ (chave diferente)
DUPLICIDADE_MESMA = "204"  # esta mesma nota já foi autorizada
DENEGADAS = {"110", "301", "302", "303"}
MAX_PULOS = 5
ATRASO_RELOGIO = dt.timedelta(seconds=60)


def _dig(t) -> str:
    return re.sub(r"\D", "", str(t or ""))


class EmissorNfe:
    def __init__(self, contas: Contas, *, producao: bool, fabrica_sefaz=nfe.Sefaz, agora=None):
        # `producao` = o servidor PERMITE nota com valor fiscal; cada pedido escolhe (`ambiente`, padrão "teste").
        self.c, self.producao, self.fabrica_sefaz = contas, producao, fabrica_sefaz
        self.agora = agora or (lambda: dt.datetime.now(dt.timezone.utc))
        self.c.bd.executescript(ESQUEMA)
        tem = {r[1] for r in self.c.bd.execute("pragma table_info(nfe_notas)").fetchall()}
        for col, tipo in COLUNAS_NOVAS.items():
            if col not in tem:
                self.c.bd.execute(f"alter table nfe_notas add column {col} {tipo}")

    # ------------------------------------------------------------------ cadastro fiscal

    def cadastro(self, usuario_id: str, empresa_id: str) -> dict:
        emp = self.c.empresa(usuario_id, empresa_id)
        linha = self.c.bd.execute("select dados from nfe_cadastro where empresa_id = ?", (empresa_id,)).fetchone()
        dados = json.loads(linha[0]) if linha else {}
        uf = nfe.UF_DO_CUF.get(str(emp["municipio_ibge"])[:2], "")
        return {"empresa_id": empresa_id, "regime": emp["regime"], "municipio_ibge": str(emp["municipio_ibge"]), "uf": uf,
                "pronto": bool(dados.get("ie")) and emp["regime"] in nfe.CRT,
                "proximo_teste": self._ultimo(empresa_id, False, int(dados.get("serie_teste") or 1)) + 1,
                "proximo_producao": self._ultimo(empresa_id, True, int(dados.get("serie_producao") or 1)) + 1,
                **{k: dados.get(k, "") for k in CADASTRO}}

    def salvar_cadastro(self, usuario_id: str, empresa_id: str, d: dict) -> dict:
        emp = self.c.empresa(usuario_id, empresa_id)
        uf = nfe.UF_DO_CUF.get(str(emp["municipio_ibge"])[:2], "")
        dados = {k: str(d.get(k) or "").strip() for k in CADASTRO}
        dados["uf"] = uf  # a UF sai do município cadastrado: não se escolhe outra
        if not re.fullmatch(r"\d{2,14}", _dig(dados["ie"])):
            raise Erro(422, "ie_invalida", "inscrição estadual: só números (de 2 a 14)")
        for serie in ("serie_teste", "serie_producao"):
            dados[serie] = dados[serie] or "1"
            if not re.fullmatch(r"\d{1,3}", dados[serie]):
                raise Erro(422, "serie_invalida", "série da NF-e é de 0 a 999")
        end = self._endereco_emitente(emp, dados)
        try:
            end.validar("endereço da empresa")
        except nfe.NfeInvalida as e:
            raise Erro(422, "endereco_invalido", str(e)) from None
        with self.c.trava:
            self.c.bd.execute("insert into nfe_cadastro values (?, ?, ?) on conflict(empresa_id) do update set "
                              "dados = excluded.dados, atualizada = excluded.atualizada",
                              (empresa_id, json.dumps(dados, ensure_ascii=False), _agora()))
        # Quem já emite em outro sistema continua a numeração de lá: "próximo número" vale só para subir, nunca descer
        # (descer reusaria número que a SEFAZ já conhece e daria 539 em toda nota).
        for producao, chave in ((False, "proximo_teste"), (True, "proximo_producao")):
            if d.get(chave):
                self._definir_proximo(empresa_id, producao, int(dados["serie_producao" if producao else "serie_teste"]),
                                      d.get(chave))
        return self.cadastro(usuario_id, empresa_id)

    def buscar_ie(self, usuario_id: str, empresa_id: str, mestra: bytes) -> dict:
        """Inscrição estadual pela Consulta Cadastro da SEFAZ da UF da empresa, com o A1 dela (Thiago, 24/11: o dono não
        digita IE). Grava só quando a SEFAZ devolve EXATAMENTE uma IE habilitada (cSit 1) deste CNPJ nesta UF; nos outros
        casos não grava nada e diz por quê. IE já preenchida não é trocada. O endereço que a SEFAZ devolve completa só os
        campos vazios do cadastro, e só se o município bater com o da empresa. Certificado e senha não saem daqui."""
        emp = self.c.empresa(usuario_id, empresa_id)
        uf = nfe.UF_DO_CUF.get(str(emp["municipio_ibge"])[:2], "")
        linha = self.c.bd.execute("select dados from nfe_cadastro where empresa_id = ?", (empresa_id,)).fetchone()
        dados = json.loads(linha[0]) if linha else {}
        base = {"uf": uf, "cnpj": emp["cnpj"]}
        if dados.get("ie"):
            return base | {"status": "ja_preenchida", "ie": dados["ie"], "gravou": False}
        if nfe.url_cadastro(uf) is None:
            return base | {"status": "uf_sem_servico", "gravou": False,
                           "mensagem": f"a SEFAZ de {uf or '?'} não oferece a consulta de cadastro: informe a IE no cadastro"}
        pfx, senha = self.c.abrir_certificado(usuario_id, empresa_id, mestra)
        r = self.fabrica_sefaz(uf=uf, producao=True, pfx=pfx, senha=senha).consultar_cadastro(emp["cnpj"])
        if not r.alcancou:
            return base | {"status": "sefaz_sem_resposta", "gravou": False, "mensagem": "a SEFAZ não respondeu; tente de novo"}
        if r.cstat not in ("111", "112"):
            return base | {"status": "sefaz_recusou", "gravou": False, "cstat": r.cstat, "mensagem": r.motivo[:200]}
        cnpj = _dig(emp["cnpj"])
        ativas = [i for i in r.inscricoes if i["situacao"] == "1" and i["uf"] == uf and i["cnpj"] == cnpj
                  and re.fullmatch(r"\d{2,14}", i["ie"])]
        if len(ativas) != 1:
            return base | {"status": "sem_ie_ativa" if not ativas else "varias_ie", "gravou": False, "cstat": r.cstat,
                           "ies": [i["ie"] for i in ativas],
                           "mensagem": "a SEFAZ não tem IE habilitada para este CNPJ nesta UF" if not ativas else
                           "a SEFAZ devolveu mais de uma IE habilitada: escolha a certa no cadastro"}
        achada = ativas[0]
        dados = {k: str(dados.get(k) or "") for k in CADASTRO} | {"ie": achada["ie"], "uf": uf}
        completados = []
        end = achada["endereco"]
        if end["municipio_ibge"] == str(emp["municipio_ibge"]):
            for k in ("logradouro", "numero", "complemento", "bairro", "cep", "municipio"):
                if not dados[k] and end[k]:
                    dados[k] = end[k]
                    completados.append(k)
        with self.c.trava:
            self.c.bd.execute("insert into nfe_cadastro values (?, ?, ?) on conflict(empresa_id) do update set "
                              "dados = excluded.dados, atualizada = excluded.atualizada",
                              (empresa_id, json.dumps(dados, ensure_ascii=False), _agora()))
        return base | {"status": "preenchida", "ie": achada["ie"], "gravou": True, "endereco_completado": completados}

    def _definir_proximo(self, empresa_id: str, producao: bool, serie: int, proximo) -> None:
        try:
            n = int(str(proximo))
        except ValueError:
            raise Erro(422, "numero_invalido", "próximo número é inteiro") from None
        if not (1 <= n <= 999_999_999):
            raise Erro(422, "numero_invalido", "próximo número de 1 a 999.999.999")
        atual = self._ultimo(empresa_id, producao, serie)
        if n - 1 < atual:
            raise Erro(409, "numero_para_tras", f"a série {serie} já está no número {atual}; o próximo só pode subir")
        with self.c.trava:
            self.c.bd.execute("insert into nfe_numeracao values (?, ?, ?, ?) on conflict(empresa_id, producao, serie) "
                              "do update set ultimo = excluded.ultimo", (empresa_id, int(producao), serie, n - 1))

    def _ultimo(self, empresa_id: str, producao: bool, serie: int) -> int:
        linha = self.c.bd.execute("select ultimo from nfe_numeracao where empresa_id = ? and producao = ? and serie = ?",
                                  (empresa_id, int(producao), serie)).fetchone()
        return linha[0] if linha else 0

    def _reservar(self, empresa_id: str, producao: bool, serie: int) -> int:
        with self.c.trava:
            self.c.bd.execute("insert or ignore into nfe_numeracao values (?, ?, ?, 0)", (empresa_id, int(producao), serie))
            self.c.bd.execute("update nfe_numeracao set ultimo = ultimo + 1 where empresa_id = ? and producao = ? and serie = ?",
                              (empresa_id, int(producao), serie))
            return self.c.bd.execute("select ultimo from nfe_numeracao where empresa_id = ? and producao = ? and serie = ?",
                                     (empresa_id, int(producao), serie)).fetchone()[0]

    def _devolver_numero(self, empresa_id: str, producao: bool, serie: int, numero: int) -> None:
        """Número de nota recusada volta só se foi o último reservado: no meio, devolver daria o mesmo número a duas."""
        with self.c.trava:
            self.c.bd.execute("update nfe_numeracao set ultimo = ultimo - 1 where empresa_id = ? and producao = ? "
                              "and serie = ? and ultimo = ?", (empresa_id, int(producao), serie, numero))

    @staticmethod
    def _resp_tec(emp: dict, cad: dict) -> nfe.RespTec | None:
        """Quem responde tecnicamente pelo emissor: o que o servidor declara (NFE_RESP_TEC_*) ou, sem isso, a própria
        empresa (sistema de uso próprio), com o telefone do cadastro fiscal. Sem telefone, o grupo não vai (SC recusa
        com 972, as outras UFs medidas aceitam): telefone inventado na nota é pior que a recusa."""
        env = os.environ
        fone = env.get("NFE_RESP_TEC_FONE") or cad.get("telefone", "")
        if not nfe._dig(fone):
            return None
        return nfe.RespTec(cnpj=env.get("NFE_RESP_TEC_CNPJ") or emp["cnpj"], contato=env.get("NFE_RESP_TEC_CONTATO") or emp["razao"],
                           email=env.get("NFE_RESP_TEC_EMAIL") or "james@genesisinnovation.io", fone=fone)

    @staticmethod
    def _endereco_emitente(emp: dict, d: dict) -> nfe.Endereco:
        return nfe.Endereco(logradouro=d.get("logradouro", ""), numero=d.get("numero", ""), bairro=d.get("bairro", ""),
                            municipio_ibge=str(emp["municipio_ibge"]), municipio=d.get("municipio", ""),
                            uf=nfe.UF_DO_CUF.get(str(emp["municipio_ibge"])[:2], ""), cep=d.get("cep", ""),
                            complemento=d.get("complemento", ""), telefone=d.get("telefone", ""))

    # ------------------------------------------------------------------ notas

    def nota_por_id(self, nota_id: str) -> dict:
        n = dict(self.c.bd.execute("select * from nfe_notas where id = ?", (nota_id,)).fetchone())
        n["pedido"], n["erros"] = json.loads(n["pedido"]), json.loads(n["erros"])
        return n

    # Avisado quando a nota chega a uma situação final (nfe): (tipo, empresa_id, nota pública). O webhook pendura aqui.
    ao_mudar = None
    FINAIS = ("emitida", "recusada", "denegada", "cancelada")

    def _salvar(self, nota_id: str, **campos) -> dict:
        anterior = None
        if campos.get("status") in self.FINAIS and self.ao_mudar:
            linha = self.c.bd.execute("select status from nfe_notas where id = ?", (nota_id,)).fetchone()
            anterior = linha[0] if linha else None
        nota = self._salvar_sem_aviso(nota_id, **campos)
        if campos.get("status") in self.FINAIS and self.ao_mudar and anterior != campos["status"]:
            try:
                self.ao_mudar("nfe", nota["empresa_id"], self.publica(nota))
            except Exception as e:  # noqa: BLE001 (aviso nunca derruba a emissão)
                print(f"webhook: aviso da nota {nota_id} falhou: {type(e).__name__}", file=sys.stderr)
        return nota

    def _salvar_sem_aviso(self, nota_id: str, **campos) -> dict:
        campos["atualizada"] = _agora()
        if "erros" in campos:
            campos["erros"] = json.dumps(campos["erros"], ensure_ascii=False)
        with self.c.trava:
            self.c.bd.execute(f"update nfe_notas set {', '.join(f'{k} = ?' for k in campos)} where id = ?",
                              (*campos.values(), nota_id))
        return self.nota_por_id(nota_id)

    @staticmethod
    def publica(n: dict) -> dict:
        p = n["pedido"]
        return {k: n[k] for k in ("id", "ref", "status", "serie", "numero", "chave", "protocolo", "erros", "criada")} | {
            "producao": bool(n["producao"]), "valor": p.get("total"), "destinatario": p["destinatario"].get("nome", ""),
            "pedido": p}

    def notas(self, usuario_id: str, empresa_id: str, limite: int = 50) -> list[dict]:
        self.c.empresa(usuario_id, empresa_id)
        ids = self.c.bd.execute("select id from nfe_notas where empresa_id = ? order by criada desc limit ?",
                                (empresa_id, limite)).fetchall()
        return [self.publica(self.nota_por_id(i[0])) for i in ids]

    def xml(self, usuario_id: str, empresa_id: str, nota_id: str) -> tuple[str, str]:
        self.c.empresa(usuario_id, empresa_id)
        linha = self.c.bd.execute("select id from nfe_notas where id = ? and empresa_id = ?", (nota_id, empresa_id)).fetchone()
        n = self.nota_por_id(linha[0]) if linha else None
        if not n or not n["xml"]:
            raise Erro(404, "xml_indisponivel", "o XML existe só para nota autorizada")
        return n["chave"], n["xml"]

    # ------------------------------------------------------------------ emitir

    def emitir(self, usuario_id: str, empresa_id: str, pedido: dict, *, limite_mes: int | None, mestra: bytes,
               _entrada: dict | None = None) -> dict:
        """`_entrada` só vem de `entrada_estorno` (nunca do corpo do pedido): marca a nota como de entrada própria."""
        emp = self.c.empresa(usuario_id, empresa_id)
        ref = str(pedido.get("ref") or secrets.token_urlsafe(12))
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", ref):
            raise Erro(422, "ref_invalido", "ref aceita letras, números e _ . : - (até 64)")
        linha = self.c.bd.execute("select id from nfe_notas where empresa_id = ? and ref = ?", (empresa_id, ref)).fetchone()
        existente = self.nota_por_id(linha[0]) if linha else None
        # Cancelada também é final: o mesmo ref nunca vira uma segunda nota (a expedição pede de novo e precisa ver isso).
        if existente and existente["status"] in ("emitida", "denegada", "cancelada"):
            return self.publica(existente)
        cad = self.cadastro(usuario_id, empresa_id)
        if emp["regime"] not in nfe.CRT:
            raise Erro(422, "regime_sem_nfe", "NF-e por aqui é para Simples Nacional e MEI; regime normal ainda não")
        if not cad["pronto"]:
            raise Erro(409, "cadastro_nfe_incompleto", "preencha o cadastro da NF-e da empresa (IE e endereço) antes")
        p = self._validar(pedido) | (_entrada or {})
        if p["producao"] and not self.producao:
            raise Erro(403, "producao_desligada", "este servidor só emite nota de teste (sem valor fiscal)")
        if existente and bool(existente["producao"]) != p["producao"]:
            raise Erro(409, "ref_em_outro_ambiente", "este ref já foi usado no outro ambiente; use um ref novo")
        pfx, senha = self.c.abrir_certificado(usuario_id, empresa_id, mestra)
        sefaz = self.fabrica_sefaz(uf=cad["uf"], producao=p["producao"], pfx=pfx, senha=senha)
        chave_priv, cert, _ = pkcs12.load_key_and_certificates(pfx, senha.encode())
        if existente and existente["status"] == "desconhecida":
            return self.publica(self._retomar(sefaz, emp, cad, existente, chave_priv, cert))
        serie = int(cad["serie_producao" if p["producao"] else "serie_teste"])
        if existente:  # recusada ou pendente: tenta de novo com o pedido novo, no mesmo número se ele ainda for dela
            self.c.consumir_nota(empresa_id, limite_mes)
            nota = self._salvar(existente["id"], pedido=json.dumps(p, ensure_ascii=False), mes=mes_atual(), status="pendente")
            if nota["serie"] != serie or self._ultimo(empresa_id, p["producao"], serie) < nota["numero"]:
                nota = self._salvar(nota["id"], serie=serie, numero=self._reservar(empresa_id, p["producao"], serie))
        else:
            self.c.consumir_nota(empresa_id, limite_mes)
            nota_id = f"nfe_{secrets.token_urlsafe(12)}"
            numero = self._reservar(empresa_id, p["producao"], serie)
            with self.c.trava:
                self.c.bd.execute("insert into nfe_notas (id, empresa_id, ref, status, pedido, producao, serie, numero, mes, "
                                  "criada, atualizada) values (?, ?, ?, 'pendente', ?, ?, ?, ?, ?, ?, ?)",
                                  (nota_id, empresa_id, ref, json.dumps(p, ensure_ascii=False), int(p["producao"]), serie,
                                   numero, mes_atual(), _agora(), _agora()))
            nota = self.nota_por_id(nota_id)
        return self.publica(self._enviar(sefaz, emp, cad, nota, chave_priv, cert))

    def _validar(self, p: dict) -> dict:
        ambiente = str(p.get("ambiente") or "teste")
        if ambiente not in ("teste", "producao"):
            raise Erro(422, "ambiente_invalido", 'ambiente é "teste" (sem valor fiscal) ou "producao" (valor fiscal)')
        dest = p.get("destinatario")
        itens = p.get("itens")
        if not isinstance(dest, dict) or not isinstance(itens, list) or not itens:
            raise Erro(422, "pedido_invalido", "a NF-e precisa de destinatario e de itens")
        try:
            venda_itens = [self._item(i) for i in itens]
            frete = nfe._dec(p.get("frete") or 0, "frete")
        except nfe.NfeInvalida as e:
            raise Erro(422, "nfe_invalida", str(e)) from None
        except (TypeError, AttributeError):
            raise Erro(422, "pedido_invalido", "cada item é um objeto com codigo, descricao, ncm, quantidade e valor_unitario") from None
        total = sum((i.total for i in venda_itens), Decimal(0)) + frete
        pags = p.get("pagamentos") or [{"forma": str(p.get("forma_pagamento") or "pix"), "valor": str(total)}]
        return {"producao": ambiente == "producao", "ambiente": ambiente, "itens": itens, "frete": str(frete),
                "total": f"{total:.2f}", "pagamentos": pags, "presencial": bool(p.get("presencial")),
                "natureza": str(p.get("natureza") or "VENDA DE MERCADORIA"), "informacoes": str(p.get("informacoes") or ""),
                "destinatario": {k: str(dest.get(k) or "") for k in ("documento", "nome", "ie", "email", "cep", "logradouro",
                                                                      "numero", "complemento", "bairro", "municipio_ibge",
                                                                      "municipio", "uf")}}

    @staticmethod
    def _item(i: dict) -> nfe.Item:
        return nfe.Item(codigo=str(i.get("codigo") or ""), descricao=str(i.get("descricao") or ""), ncm=str(i.get("ncm") or ""),
                        quantidade=nfe._dec(i.get("quantidade") or 1, "quantidade"),
                        valor_unitario=nfe._dec(i.get("valor_unitario"), "valor_unitario"), unidade=str(i.get("unidade") or "UN"),
                        gtin=str(i.get("gtin") or ""), cfop=str(i.get("cfop") or ""), csosn=str(i.get("csosn") or "102"),
                        origem=str(i.get("origem") or "0"), cest=str(i.get("cest") or ""))

    def _venda(self, emp: dict, cad: dict, nota: dict) -> nfe.Venda:
        p, d = nota["pedido"], nota["pedido"]["destinatario"]
        return nfe.Venda(
            emitente=nfe.Emitente(cnpj=emp["cnpj"], razao=emp["razao"], ie=cad["ie"], regime=emp["regime"],
                                  endereco=self._endereco_emitente(emp, cad), fantasia=cad.get("fantasia", "")),
            destinatario=nfe.Destinatario(documento=d["documento"], nome=d["nome"], ie=d["ie"], email=d["email"],
                                          endereco=nfe.Endereco(d["logradouro"], d["numero"], d["bairro"], d["municipio_ibge"],
                                                                d["municipio"], d["uf"].upper(), d["cep"], d["complemento"])),
            itens=[self._item(i) for i in p["itens"]],
            pagamentos=[nfe.Pagamento(str(x.get("forma") or ""), nfe._dec(x.get("valor"), "pagamento"),
                                      str(x.get("descricao") or "")) for x in p["pagamentos"]],
            serie=nota["serie"], numero=nota["numero"], producao=p["producao"],
            emitida_em=self.agora() - ATRASO_RELOGIO, frete=Decimal(p["frete"]), presencial=p["presencial"],
            natureza=p["natureza"], informacoes=p["informacoes"], resp_tec=self._resp_tec(emp, cad),
            entrada=bool(p.get("entrada")), finalidade=str(p.get("finalidade") or "1"),
            referenciadas=tuple(r for r in [p.get("referenciada")] if r))

    def _recusar(self, emp: dict, nota: dict, erros: list[dict]) -> dict:
        self.c.devolver_nota(emp["id"], nota["mes"])
        self._devolver_numero(emp["id"], bool(nota["producao"]), nota["serie"], nota["numero"])
        return self._salvar(nota["id"], status="recusada", erros=erros)

    def _enviar(self, sefaz, emp: dict, cad: dict, nota: dict, chave_priv, cert, pulos: int = 0) -> dict:
        try:
            chave, xml = nfe.montar(self._venda(emp, cad, nota))
        except nfe.NfeInvalida as e:
            return self._recusar(emp, nota, [{"codigo": "entrada", "mensagem": str(e)}])
        except (ValueError, KeyError) as e:
            return self._recusar(emp, nota, [{"codigo": "entrada", "mensagem": f"dado inválido: {e}"}])
        assinado = nfe.assinar(xml, chave_priv, cert)
        # Gravado antes de enviar: sem resposta, a retomada consulta ESTA chave e reenvia ESTE XML.
        nota = self._salvar(nota["id"], chave=chave, xml_assinado=assinado, status="desconhecida")
        r = sefaz.autorizar(assinado, lote=str(secrets.randbelow(10**15)))
        return self._resultado(sefaz, emp, cad, nota, r, chave_priv, cert, pulos)

    def _resultado(self, sefaz, emp, cad, nota, r: nfe.Retorno, chave_priv, cert, pulos: int) -> dict:
        if not r.alcancou:
            return nota
        if r.autorizada:
            return self._salvar(nota["id"], status="emitida", protocolo=r.protocolo, erros=[],
                                xml=nfe.nfe_proc(nota["xml_assinado"], r.prot_xml))
        if r.cstat in DENEGADAS:
            return self._salvar(nota["id"], status="denegada", erros=[{"codigo": r.cstat, "mensagem": r.motivo}])
        if r.cstat == DUPLICIDADE_MESMA:
            return self._retomar(sefaz, emp, cad, nota, chave_priv, cert)
        if r.cstat == DUPLICIDADE_OUTRA and pulos < MAX_PULOS:
            nota = self._salvar(nota["id"], numero=self._reservar(emp["id"], bool(nota["producao"]), nota["serie"]))
            return self._enviar(sefaz, emp, cad, nota, chave_priv, cert, pulos + 1)
        return self._recusar(emp, nota, [{"codigo": r.cstat or "sefaz", "mensagem": r.motivo or "recusada"}])

    def _retomar(self, sefaz, emp, cad, nota, chave_priv, cert) -> dict:
        """Nota sem resposta: pergunta pela chave antes de qualquer coisa."""
        q = sefaz.consultar(nota["chave"])
        if not q.alcancou:
            return nota
        if q.autorizada:
            return self._salvar(nota["id"], status="emitida", protocolo=q.protocolo, erros=[],
                                xml=nfe.nfe_proc(nota["xml_assinado"], q.prot_xml))
        if q.cstat == NAO_CONSTA:
            r = sefaz.autorizar(nota["xml_assinado"], lote=str(secrets.randbelow(10**15)))
            return self._resultado(sefaz, emp, cad, nota, r, chave_priv, cert, 0)
        return nota

    # ------------------------------------------------------------------ entrada própria que anula uma saída
    # Nasceu das NF-e 8 e 13 da filial de Palhoça (série 7, 11/2026): a mercadoria saiu pela matriz no Rio e as notas
    # passaram das 24 h do cancelamento. A saída não se apaga: emite-se uma NF-e de ENTRADA (tpNF 0) do próprio emitente,
    # com a chave dela em NFref, os mesmos itens, quantidades, valores e destinatário, e o CFOP e a natureza que o
    # contador escolher (o código não fixa CFOP fiscal).

    def entrada_estorno(self, usuario_id: str, empresa_id: str, *, chave_referenciada: str, cfop: str, natureza: str,
                        ambiente: str = "teste", finalidade: str = "1", limite_mes: int | None, mestra: bytes) -> dict:
        emp = self.c.empresa(usuario_id, empresa_id)
        chave = _dig(chave_referenciada)
        if len(chave) != 44:
            raise Erro(422, "chave_invalida", "chave da NF-e referenciada tem 44 dígitos")
        cfop = str(cfop or "").strip()
        if not re.fullmatch(r"[123]\d{3}", cfop):
            raise Erro(422, "cfop_invalido", "CFOP de entrada tem 4 dígitos e começa com 1, 2 ou 3 (o contador escolhe)")
        if not nfe._texto(natureza, 60):
            raise Erro(422, "natureza_obrigatoria", "informe a natureza da operação (ex.: o que o contador indicou)")
        ambiente = {"homologacao": "teste"}.get(str(ambiente or ""), str(ambiente or ""))
        if ambiente not in ("teste", "producao"):
            raise Erro(422, "ambiente_invalido", 'ambiente é "homologacao"/"teste" (sem valor fiscal) ou "producao"')
        if str(finalidade) not in nfe.FINALIDADES:
            raise Erro(422, "finalidade_invalida", "finalidade: 1 (normal) ou 4 (devolução)")
        linha = self.c.bd.execute("select id from nfe_notas where empresa_id = ? and chave = ?", (empresa_id, chave)).fetchone()
        if not linha or chave[6:20] != _dig(emp["cnpj"]):
            raise Erro(404, "referenciada_nao_encontrada", "a chave não é de uma NF-e desta empresa emitida por aqui")
        ref_nota = self.nota_por_id(linha[0])
        orig = ref_nota["pedido"]
        if ref_nota["status"] != "emitida" or not ref_nota["protocolo"] or orig.get("entrada"):
            raise Erro(409, "referenciada_nao_autorizada", "só se anula por aqui uma NF-e de saída autorizada (status emitida)")
        if ambiente == "producao" and not ref_nota["producao"]:
            raise Erro(409, "referenciada_de_teste", "nota de produção não referencia nota de homologação")
        # Uma anulação por chave e ambiente: repetir devolve a mesma nota, nunca uma segunda.
        ref = f"estorno-{'teste-' if ambiente == 'teste' else ''}{chave}"
        existe = self.c.bd.execute("select id from nfe_notas where empresa_id = ? and ref = ?", (empresa_id, ref)).fetchone()
        if existe and self.nota_por_id(existe[0])["status"] in ("emitida", "denegada", "cancelada"):
            return self.publica(self.nota_por_id(existe[0]))
        # A situação de AGORA na SEFAZ, no ambiente da nota referenciada: cancelada por fora não se anula de novo.
        pfx, senha = self.c.abrir_certificado(usuario_id, empresa_id, mestra)
        q = self.fabrica_sefaz(uf=nfe.UF_DO_CUF.get(chave[:2], ""), producao=bool(ref_nota["producao"]), pfx=pfx,
                               senha=senha).consultar(chave)
        if not q.alcancou:
            raise Erro(502, "sefaz_sem_resposta", "a SEFAZ não respondeu à consulta da nota referenciada; nada foi emitido")
        if not q.autorizada:
            raise Erro(409, "referenciada_nao_autorizada", f"a SEFAZ diz que a nota referenciada não está autorizada: "
                       f"{q.cstat} {q.motivo}".strip()[:300])
        itens = [i | {"cfop": cfop} for i in orig["itens"]]
        pedido = {"ref": ref, "ambiente": ambiente, "destinatario": orig["destinatario"], "itens": itens,
                  "frete": orig.get("frete") or "0", "presencial": orig.get("presencial", False), "natureza": natureza,
                  "pagamentos": [{"forma": "sem_pagamento", "valor": "0"}],
                  "informacoes": f"NF-e de entrada para anulacao da NF-e {chave} (serie {ref_nota['serie']}, numero "
                                 f"{ref_nota['numero']}), autorizada sob o protocolo {ref_nota['protocolo']}."}
        return self.emitir(usuario_id, empresa_id, pedido, limite_mes=limite_mes, mestra=mestra,
                           _entrada={"entrada": True, "finalidade": str(finalidade), "referenciada": chave})

    # ------------------------------------------------------------------ cancelar (evento 110111)

    def cancelar(self, usuario_id: str, empresa_id: str, nota_id: str, *, justificativa: str, mestra: bytes) -> dict:
        """Cancelamento na SEFAZ da UF, no ambiente em que a NOTA saiu. Antes de mandar o evento, consulta a chave: nota já
        cancelada na SEFAZ (por outro sistema, ou por um evento cuja resposta se perdeu) só é registrada aqui, sem evento
        novo. Fora de 24 h da autorização recusa aqui: o cancelamento extemporâneo é pedido à SEFAZ da UF, não por evento."""
        emp = self.c.empresa(usuario_id, empresa_id)
        linha = self.c.bd.execute("select id from nfe_notas where id = ? and empresa_id = ?", (nota_id, empresa_id)).fetchone()
        if not linha:
            raise Erro(404, "nota_nao_encontrada", "nota não encontrada")
        nota = self.nota_por_id(nota_id)
        if nota["status"] == "cancelada":
            return self.publica(nota)
        if nota["status"] != "emitida" or not nota["chave"] or not nota["protocolo"]:
            raise Erro(409, "nota_nao_emitida", "só nota emitida (autorizada) pode ser cancelada")
        try:
            xjust = nfe.texto_evento(justificativa, 15, 255, "justificativa")
        except nfe.NfeInvalida as e:
            raise Erro(422, "justificativa_invalida", str(e)) from None
        cad = self.cadastro(usuario_id, empresa_id)
        pfx, senha = self.c.abrir_certificado(usuario_id, empresa_id, mestra)
        producao = bool(nota["producao"])
        sefaz = self.fabrica_sefaz(uf=nfe.UF_DO_CUF.get(nota["chave"][:2], cad["uf"]), producao=producao, pfx=pfx, senha=senha)
        q = sefaz.consultar(nota["chave"])
        if not q.alcancou:  # nunca manda evento às cegas: sem saber a situação de agora, não cancela
            raise Erro(502, "sefaz_sem_resposta", "a SEFAZ não respondeu à consulta da nota; nada foi enviado. Tente de novo.")
        if q.cstat in nfe.CANCELADA:
            return self.publica(self._salvar(nota_id, status="cancelada", erros=[]))
        autorizada_em = self._autorizada_em(nota)
        if autorizada_em and self.agora() - autorizada_em > nfe.PRAZO_CANCELAMENTO:
            raise Erro(409, "fora_do_prazo", "passou de 24 h da autorização: o cancelamento agora é pedido à SEFAZ da UF "
                       "(extemporâneo), não por aqui")
        chave_priv, cert, _ = pkcs12.load_key_and_certificates(pfx, senha.encode())
        try:
            evento = nfe.montar_cancelamento(chave=nota["chave"], protocolo=nota["protocolo"], cnpj=emp["cnpj"],
                                             producao=producao, justificativa=xjust, quando=self.agora() - ATRASO_RELOGIO)
        except nfe.NfeInvalida as e:
            raise Erro(422, "cancelamento_invalido", str(e)) from None
        assinado = nfe.assinar(evento, chave_priv, cert)
        r = sefaz.evento(assinado, lote=str(secrets.randbelow(10**15)))
        if r.alcancou and r.registrado:
            return self.publica(self._salvar(nota_id, status="cancelada", erros=[], evento_xml=nfe.proc_evento(assinado, r.ret_xml)))
        confere = sefaz.consultar(nota["chave"])  # sem resposta ou recusa: a SEFAZ pode ter registrado mesmo assim
        if confere.alcancou and confere.cstat in nfe.CANCELADA:
            return self.publica(self._salvar(nota_id, status="cancelada", erros=[]))
        if not r.alcancou:
            raise Erro(502, "sefaz_sem_resposta", "a SEFAZ não respondeu; a nota segue emitida. Tente de novo.")
        raise Erro(422, "cancelamento_recusado", f"{r.cstat} {r.motivo}".strip()[:300] or "recusado pela SEFAZ")

    @staticmethod
    def _autorizada_em(nota: dict) -> dt.datetime | None:
        """Quando a SEFAZ autorizou (dhRecbto do protocolo); sem ele, quando a nota foi criada aqui (sempre antes)."""
        m = re.search(r"<dhRecbto>([^<]+)</dhRecbto>", nota.get("xml") or "")
        for valor in ((m.group(1),) if m else ()) + (str(nota.get("criada") or ""),):
            try:
                quando = dt.datetime.fromisoformat(valor)
            except ValueError:
                continue
            return quando if quando.tzinfo else quando.replace(tzinfo=dt.timezone.utc)
        return None
