"""A mesma empresa (CNPJ) em 2, 3, N contas, e vários logins num cadastro só (ordem do Thiago, 30/11: "seja água").

Caso real: o contador Beto com duas contas Google e o mesmo CNPJ nas duas; o banco recusava com 409 cnpj_de_outra_conta.
A empresa continua UMA linha (a numeração da DPS é por empresa e não pode repetir); o vínculo é que é muitos-para-muitos,
e quem entra numa empresa que já existe prova com o A1 dela."""
from __future__ import annotations

import base64
import sqlite3
import sys
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_conta_web
from test_conta_web import _api, _req
from test_contas import CNPJ, MESTRA, SENHA, fazer_pfx
from test_emissor import SefinFalsa, ok

import cadastro
import contas
import webhook

OUTRO_CNPJ = "11222333000181"
app = test_conta_web.app  # a fixture do servidor de teste (porta HTTP de verdade), com o mesmo nome


@pytest.fixture()
def c(tmp_path):
    return contas.Contas(tmp_path / "nota.db", b"s" * 32)


def _login(c, sub, email):
    return c.entrar_google({"sub": sub, "email": email, "verificado": True})


def _duas_contas_mesma_empresa(c):
    a, b = _login(c, "ga", "beto@exemplo.com"), _login(c, "gb", "escritorio@exemplo.com")
    e = c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    c.guardar_certificado(b["id"], c.cadastrar_empresa(b["id"], CNPJ, "Empresa", 4205407)["empresa_id"],
                          fazer_pfx(), SENHA, MESTRA)
    return a, b, e


# ------------------------------------------------------------ empresa em N contas

def test_segunda_conta_com_certificado_do_cnpj_entra_na_mesma_empresa(c):
    a, b, e = _duas_contas_mesma_empresa(c)
    assert [x["id"] for x in c.empresas(b["id"])] == [e["id"]]
    assert c.empresa(b["id"], e["id"])["certificado"]["titular"]
    assert c.bd.execute("select count(*) from empresas where cnpj = ?", (CNPJ,)).fetchone()[0] == 1
    assert sorted(c.usuarios_da_empresa(e["id"])) == sorted([a["id"], b["id"]])


def test_certificado_de_outro_cnpj_nao_cria_vinculo_nem_diz_o_cnpj_da_empresa(c):
    a = _login(c, "ga", "beto@exemplo.com")
    e = c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    intruso = _login(c, "gx", "x@exemplo.com")
    with pytest.raises(contas.Erro) as err:
        c.guardar_certificado(intruso["id"], e["id"], fazer_pfx(OUTRO_CNPJ), SENHA, MESTRA)
    assert err.value.status == 422 and CNPJ not in err.value.mensagem
    assert c.empresas(intruso["id"]) == []
    assert c.bd.execute("select count(*) from certificados").fetchone()[0] == 0


def test_sem_vinculo_nao_ve_empresa_de_outra_conta(c):
    a = _login(c, "ga", "beto@exemplo.com")
    e = c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    estranho = _login(c, "gx", "x@exemplo.com")
    for chamada in (lambda: c.empresa(estranho["id"], e["id"]),
                    lambda: c.editar_empresa(estranho["id"], e["id"], {"inscricao_municipal": "1"}),
                    lambda: c.abrir_certificado(estranho["id"], e["id"], MESTRA),
                    lambda: c.apagar_certificado(estranho["id"], e["id"]),
                    lambda: c.criar_chave(estranho["id"], "x", e["id"])):
        with pytest.raises(contas.Erro) as err:
            chamada()
        assert err.value.status == 404
    with pytest.raises(contas.Erro) as err:  # id inexistente segue 404 também na rota de certificado
        c.guardar_certificado(estranho["id"], "emp_naoexiste", fazer_pfx(), SENHA, MESTRA)
    assert err.value.status == 404


def test_mesmo_cnpj_ja_na_propria_conta_continua_409(c):
    a = _login(c, "ga", "beto@exemplo.com")
    c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    with pytest.raises(contas.Erro) as err:
        c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    assert (err.value.status, err.value.codigo) == (409, "cnpj_ja_cadastrado")


def test_qualquer_conta_vinculada_troca_o_certificado_e_vale_para_todas(c):
    a, b, e = _duas_contas_mesma_empresa(c)
    novo = fazer_pfx()
    c.guardar_certificado(a["id"], e["id"], novo, SENHA, MESTRA)
    assert c.abrir_certificado(b["id"], e["id"], MESTRA) == (novo, SENHA)


def test_editar_empresa_por_conta_vinculada_que_nao_cadastrou_grava(c):
    _, b, e = _duas_contas_mesma_empresa(c)
    assert c.editar_empresa(b["id"], e["id"], {"inscricao_municipal": "123"})["inscricao_municipal"] == "123"


def test_sair_da_empresa_tira_so_o_vinculo_e_a_ultima_conta_nao_sai(c):
    a, b, e = _duas_contas_mesma_empresa(c)
    chave = c.criar_chave(b["id"], "loja", e["id"])
    assert c.sair_da_empresa(b["id"], e["id"]) == {"saiu": True}
    assert c.empresas(b["id"]) == [] and c.empresa(a["id"], e["id"])["certificado"]
    assert c.usuario_da_chave(chave) is None  # a chave restrita àquela empresa cai junto
    with pytest.raises(contas.Erro) as err:
        c.sair_da_empresa(a["id"], e["id"])
    assert (err.value.status, err.value.codigo) == (409, "unica_conta")


def test_migracao_copia_dono_antigo_para_o_vinculo(tmp_path):
    caminho = tmp_path / "antigo.db"
    c = contas.Contas(caminho, b"s" * 32)
    a = _login(c, "ga", "beto@exemplo.com")
    e = c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    c.bd.close()
    bd = sqlite3.connect(caminho)  # banco de antes de 30/11: sem empresa_usuarios, sem cadastro_id
    bd.executescript("drop table empresa_usuarios; drop table cadastros; alter table usuarios drop column cadastro_id;")
    bd.close()
    c2 = contas.Contas(caminho, b"s" * 32)
    assert c2.empresa(a["id"], e["id"])["cnpj"] == CNPJ
    assert c2.usuarios_da_empresa(e["id"]) == [a["id"]]
    c2.bd.close()
    c3 = contas.Contas(caminho, b"s" * 32)  # idempotente: abrir de novo não duplica nem falha
    assert c3.usuarios_da_empresa(e["id"]) == [a["id"]]


def test_webhook_da_nota_vai_para_todas_as_contas_da_empresa(c):
    a, b, e = _duas_contas_mesma_empresa(c)
    w = webhook.Webhooks(c)
    publicados = []
    w.publicar = lambda uid, evento, dados: publicados.append(uid)
    w.nota_mudou("nfse", e["id"], {"status": "emitida"})
    assert sorted(publicados) == sorted([a["id"], b["id"]])


# ------------------------------------------------------------ cadastro (vários logins, uma pessoa)

def test_dois_logins_do_mesmo_cadastro_veem_as_mesmas_empresas(c):
    a, b = _login(c, "ga", "betoipu@exemplo.com"), _login(c, "gb", "fariasxerez@exemplo.com")
    ea = c.cadastrar_empresa(a["id"], CNPJ, "Empresa A", 4205407)
    eb = c.cadastrar_empresa(b["id"], OUTRO_CNPJ, "Empresa B", 4205407)
    c.vincular_cadastro(a["id"], b["id"])
    assert {x["id"] for x in c.empresas(a["id"])} == {ea["id"], eb["id"]} == {x["id"] for x in c.empresas(b["id"])}
    assert c.empresa(a["id"], eb["id"])["razao"] == "Empresa B"
    with pytest.raises(contas.Erro) as err:  # mesmo CNPJ já no cadastro: 409, não "confirme com certificado"
        c.cadastrar_empresa(b["id"], CNPJ, "Empresa A", 4205407)
    assert err.value.codigo == "cnpj_ja_cadastrado"


def test_login_de_outro_cadastro_nao_ve_empresa(c):
    a, b = _login(c, "ga", "a@exemplo.com"), _login(c, "gb", "b@exemplo.com")
    x = _login(c, "gx", "x@exemplo.com")
    e = c.cadastrar_empresa(a["id"], CNPJ, "Empresa", 4205407)
    c.vincular_cadastro(a["id"], b["id"])
    assert c.empresas(x["id"]) == []
    with pytest.raises(contas.Erro):
        c.empresa(x["id"], e["id"])


def test_vincular_cadastro_e_idempotente_e_junta_cadastros_inteiros(c):
    a, b, d, f = (_login(c, f"g{i}", f"{i}@exemplo.com") for i in "abdf")
    c.vincular_cadastro(a["id"], b["id"])
    c.vincular_cadastro(a["id"], b["id"])
    c.vincular_cadastro(d["id"], f["id"])
    r = c.vincular_cadastro(b["id"], f["id"])
    assert {u["id"] for u in r["logins"]} == {a["id"], b["id"], d["id"], f["id"]}
    assert c.bd.execute("select count(*) from cadastros").fetchone()[0] == 1
    c.separar_cadastro(f["id"])
    assert [u["id"] for u in c.cadastro_de(f["id"])] == [f["id"]]
    assert f["id"] not in {u["id"] for u in c.cadastro_de(a["id"])}


def test_cli_do_cadastro_vincula_e_separa(c, capsys):
    a, b = _login(c, "ga", "a@exemplo.com"), _login(c, "gb", "b@exemplo.com")
    assert cadastro.main(["vincular", a["id"], b["id"]], c) == 0
    assert set(c.logins(b["id"])) == {a["id"], b["id"]}
    assert cadastro.main(["separar", b["id"]], c) == 0 and c.logins(b["id"]) == [b["id"]]
    assert cadastro.main(["vincular", a["id"], "usu_naoexiste"], c) == 1


# ------------------------------------------------------------ pela porta HTTP

def test_post_de_cnpj_de_outra_conta_responde_202_e_o_certificado_dá_acesso(app):
    c = app["c"]
    dono = _login(c, "g2", "beto@exemplo.com")
    e = c.cadastrar_empresa(dono["id"], CNPJ, "Empresa", 4205407)
    st, r = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "Empresa", "municipio_ibge": 4205407})
    assert st == 202 and r["codigo"] == "confirme_com_certificado" and r["empresa_id"] == e["id"]
    assert _api(app, "GET", f"/conta/empresas/{e['id']}/notas")[0] == 404
    st, _ = _api(app, "POST", f"/conta/empresas/{e['id']}/certificado",
                 {"pfx_base64": base64.b64encode(fazer_pfx()).decode(), "senha": SENHA})
    assert st == 201
    assert _api(app, "GET", f"/conta/empresas/{e['id']}/notas")[0] == 200


def test_numeracao_continua_unica_com_duas_contas(app):
    c = app["c"]
    dono = _login(c, "g2", "beto@exemplo.com")
    e = c.cadastrar_empresa(dono["id"], CNPJ, "Empresa", 4205407)
    c.guardar_certificado(dono["id"], e["id"], fazer_pfx(), SENHA, MESTRA)
    c.vincular_empresa(app["u"]["id"], e["id"])
    chave_dono = c.criar_chave(dono["id"], "dono")
    SefinFalsa.roteiro = [ok(), ok()]
    pedido = {"codigo_servico": "010101", "descricao": "Site", "valor": "100,00"}
    st1, _ = _api(app, "POST", f"/conta/empresas/{e['id']}/notas", pedido | {"ref": "a"})
    st2, _, _ = _req(app["url"] + f"/conta/empresas/{e['id']}/notas", "POST", pedido | {"ref": "b"},
                      {"Authorization": f"Bearer {chave_dono}"})
    assert st1 == st2 == 201
    numeros = [r[0] for r in c.bd.execute("select numero from notas where empresa_id = ?", (e["id"],))]
    assert len(numeros) == 2 and len(set(numeros)) == 2


def test_pagamento_em_um_email_vale_para_o_cadastro_inteiro(app):
    c = app["c"]
    pago = _login(c, "g2", "pago@exemplo.com")
    c.vincular_cadastro(app["u"]["id"], pago["id"])
    _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "A", "municipio_ibge": 4205407})
    st, _ = _api(app, "POST", "/conta/empresas", {"cnpj": OUTRO_CNPJ, "razao": "B", "municipio_ibge": 4205407})
    assert st == 402  # grátis: uma empresa
    app["assinaturas"]["pago@exemplo.com"] = [{"link": "lnk_pro", "acesso": True, "status": "active"}]
    _api(app, "POST", "/conta/plano/atualizar")
    _, eu = _api(app, "GET", "/conta/eu")
    assert eu["plano"]["id"] == "pro"
    st, _ = _api(app, "POST", "/conta/empresas", {"cnpj": OUTRO_CNPJ, "razao": "B", "municipio_ibge": 4205407})
    assert st == 201


def test_sair_da_empresa_pela_porta_http(app):
    c = app["c"]
    dono = _login(c, "g2", "beto@exemplo.com")
    e = c.cadastrar_empresa(dono["id"], CNPJ, "Empresa", 4205407)
    c.vincular_empresa(app["u"]["id"], e["id"])
    st, r = _api(app, "DELETE", f"/conta/empresas/{e['id']}/vinculo")
    assert st == 200 and r == {"saiu": True}
    assert c.empresa(dono["id"], e["id"])["id"] == e["id"]
    assert _api(app, "GET", f"/conta/empresas/{e['id']}")[0] == 404
