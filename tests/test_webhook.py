"""Webhook e chave por loja: o que uma plataforma (SaaS de lava-jato, 22/11/2026) precisa para emitir pelas lojas."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_conta_web import _api, _req, app  # noqa: F401 (fixture reaproveitada)
from test_contas import CNPJ, SENHA, fazer_pfx
from test_emissor import PEDIDO, SefinFalsa, amb, ok  # noqa: F401

import contas
import sefin
import webhook


def PUBLICO(host):
    return ["93.184.216.34"] if host != "interno.exemplo" else ["10.0.0.5"]


class Relogio:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def _wh(c, respostas=None):
    enviados, relogio = [], Relogio()
    respostas = list(respostas or [])

    def enviar(url, corpo, cab):
        enviados.append((url, corpo, cab))
        return respostas.pop(0) if respostas else (200, "")
    w = webhook.Webhooks(c, enviar=enviar, resolver=PUBLICO, relogio=relogio, em_segundo_plano=False)
    return w, enviados, relogio


@pytest.mark.parametrize("url", ["http://cliente.exemplo/hook", "https://interno.exemplo/hook",
                                 "https://user:senha@cliente.exemplo/x", "ftp://cliente.exemplo"])
def test_webhook_recusa_http_rede_interna_e_credencial_na_url(amb, url):  # noqa: F811
    w, _, _ = _wh(amb[0])
    with pytest.raises(contas.Erro) as e:
        w.definir(amb[2], url)
    assert e.value.codigo == "webhook_invalido"


def test_nota_emitida_dispara_evento_assinado_que_o_cliente_consegue_conferir(amb):  # noqa: F811
    c, em, u, _ = amb
    w, enviados, _ = _wh(c)
    segredo = w.definir(u, "https://cliente.exemplo/hook")["segredo"]
    em.ao_mudar = w.nota_mudou
    SefinFalsa.roteiro = [ok()]
    from test_emissor import _emitir
    nota = _emitir(amb)
    w.processar_pendentes()
    _, corpo, cab = enviados[0]
    esperado = "sha256=" + hmac.new(segredo.encode(), cab["X-Nota-Timestamp"].encode() + b"." + corpo,
                                    hashlib.sha256).hexdigest()
    evento = json.loads(corpo)
    assert cab["X-Nota-Assinatura"] == esperado and cab["X-Nota-Evento"] == "nfse.emitida"
    assert evento["dados"]["nota"]["id"] == nota["id"] and evento["dados"]["empresa_id"] == amb[3]


def test_estado_intermediario_nao_dispara_so_a_situacao_final(amb):  # noqa: F811
    c, em, u, _ = amb
    w, enviados, _ = _wh(c)
    w.definir(u, "https://cliente.exemplo/hook")
    em.ao_mudar = w.nota_mudou
    SefinFalsa.roteiro = [sefin.Resposta(False)]  # governo não respondeu: fica "desconhecida"
    from test_emissor import _emitir
    _emitir(amb)
    w.processar_pendentes()
    assert enviados == []


def test_falha_do_cliente_tenta_de_novo_depois_e_registra_cada_tentativa(amb):  # noqa: F811
    c, _, u, e = amb
    w, enviados, relogio = _wh(c, respostas=[(500, "HTTP 500"), (0, "URLError"), (200, "")])
    w.definir(u, "https://cliente.exemplo/hook")
    w.nota_mudou("nfse", e, {"id": "nota_1", "status": "recusada"})
    w.processar_pendentes()
    assert len(enviados) == 1
    relogio.t += 31
    w.processar_pendentes()
    relogio.t += 301
    w.processar_pendentes()
    assert len(enviados) == 3
    assert [x["status_http"] for x in w.ver(u)["entregas"]] == [200, 0, 500]


def test_sem_webhook_cadastrado_nada_e_enviado(amb):  # noqa: F811
    w, enviados, _ = _wh(amb[0])
    w.nota_mudou("nfse", amb[3], {"id": "n", "status": "emitida"})
    w.processar_pendentes()
    assert enviados == []


def test_ver_o_webhook_nunca_devolve_o_segredo(amb):  # noqa: F811
    w, _, _ = _wh(amb[0])
    segredo = w.definir(amb[2], "https://cliente.exemplo/hook")["segredo"]
    assert segredo not in json.dumps(w.ver(amb[2]))


def test_redirecionamento_do_cliente_nao_e_seguido():
    # Um endereço público que redireciona para 10.x levaria o envio para dentro da rede (SSRF).
    assert webhook._SemRedirecionar().redirect_request(None, None, 302, "Found", {}, "http://10.0.0.1/") is None


# ---------------------------------------------------------------- chave por loja

def _duas_empresas(app):  # noqa: F811
    # Plataforma com várias lojas: no fixture o plano grátis de teste tem teto de 1 empresa (em produção não há teto).
    app["assinaturas"]["ana@exemplo.com"] = [{"link": "lnk_pro", "acesso": True, "status": "active"}]
    _, a = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "Loja A", "municipio_ibge": 4205407})
    _, b = _api(app, "POST", "/conta/empresas", {"cnpj": "11444777000161", "razao": "Loja B", "municipio_ibge": 4205407})
    return a, b


def _com(app, chave, metodo, caminho, corpo=None):  # noqa: F811
    return _req(app["url"] + caminho, metodo, corpo, {"Authorization": f"Bearer {chave}"})[:2]


def test_chave_da_loja_so_enxerga_e_mexe_na_propria_empresa(app):  # noqa: F811
    a, b = _duas_empresas(app)
    st, r = _api(app, "POST", "/conta/chaves", {"nome": "loja A", "empresa_id": a["id"]})
    chave_a = r["chave"]
    assert st == 201 and r["empresa_id"] == a["id"]
    assert _com(app, chave_a, "GET", f"/conta/empresas/{a['id']}")[0] == 200
    st, r = _com(app, chave_a, "GET", f"/conta/empresas/{b['id']}")
    assert st == 403 and r["erro"]["codigo"] == "chave_restrita"
    st, eu = _com(app, chave_a, "GET", "/conta/eu")
    assert st == 200 and [x["id"] for x in eu["empresas"]] == [a["id"]] and "email" not in eu["usuario"]


@pytest.mark.parametrize("metodo,caminho,corpo", [
    ("POST", "/conta/empresas", {"cnpj": "11222333000181", "razao": "X", "municipio_ibge": 4205407}),
    ("POST", "/conta/chaves", {"nome": "outra"}),
    ("PUT", "/conta/webhook", {"url": "https://cliente.exemplo/hook"}),
])
def test_chave_da_loja_nao_cria_empresa_chave_nem_webhook(app, metodo, caminho, corpo):  # noqa: F811
    a, _ = _duas_empresas(app)
    chave_a = _api(app, "POST", "/conta/chaves", {"nome": "loja A", "empresa_id": a["id"]})[1]["chave"]
    assert _com(app, chave_a, metodo, caminho, corpo)[0] == 403


def test_chave_para_empresa_de_outra_conta_e_404(app):  # noqa: F811
    st, _ = _api(app, "POST", "/conta/chaves", {"nome": "x", "empresa_id": "emp_deoutro"})
    assert st == 404


def test_loja_emite_com_a_propria_chave(app):  # noqa: F811
    a, _ = _duas_empresas(app)
    _api(app, "POST", f"/conta/empresas/{a['id']}/certificado", {"pfx_base64": base64.b64encode(fazer_pfx()).decode(),
                                                                 "senha": SENHA})
    chave_a = _api(app, "POST", "/conta/chaves", {"nome": "loja A", "empresa_id": a["id"]})[1]["chave"]
    SefinFalsa.roteiro = [ok()]
    st, nota = _com(app, chave_a, "POST", f"/conta/empresas/{a['id']}/notas",
                    {"codigo_servico": "140101", "descricao": "Lavagem completa", "valor": "80,00"})
    assert st == 201 and nota["status"] == "emitida"


def test_teste_do_webhook_diz_se_o_sistema_respondeu_sem_usar_a_chave_erro(amb):  # noqa: F811
    w, _, _ = _wh(amb[0], respostas=[(503, "HTTP 503")])
    w.definir(amb[2], "https://cliente.exemplo/hook")
    r = w.testar(amb[2])
    assert r == {"status_http": 503, "ok": False, "motivo": "HTTP 503"} and "erro" not in r
