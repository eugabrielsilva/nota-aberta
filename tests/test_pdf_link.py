"""PDF da nota pelo MCP (pedido de cliente, 30/11/2026): `pdf_url` assinado em emitir/listar, rota pública que só
serve o PDF, e `baixar_pdf_nfse` em base64. Cada teste descreve a falha que ele impede."""
from __future__ import annotations

import base64
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_conta_web import _api, _mcp, app  # noqa: F401 (fixture reaproveitada)
from test_contas import CNPJ, SENHA, fazer_pfx
from test_emissor import SefinFalsa, ok
from test_nfe import CADASTRO, PEDIDO, SefazFalsa, aut

import conta_web
import pdf_link
import sefin

PDF = b"%PDF-1.7 danfse de teste"
SEGREDO = b"s" * 32


@pytest.fixture()
def pdfs(monkeypatch):
    xmls = []
    monkeypatch.setattr(conta_web, "danfse", lambda xml, env: xmls.append(xml) or PDF)
    monkeypatch.setattr(conta_web, "danfe", lambda xml: xmls.append(xml) or b"%PDF-1.4 danfe de teste")
    return xmls


def _empresa(app, ibge=4205407):  # noqa: F811
    _, emp = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "Empresa", "municipio_ibge": ibge})
    _api(app, "POST", f"/conta/empresas/{emp['id']}/certificado", {"pfx_base64": base64.b64encode(fazer_pfx()).decode(), "senha": SENHA})
    return emp["id"]


def _abrir(app, pdf_url: str):  # noqa: F811
    """Abre o link SEM cabeçalho de autorização: é assim que a pessoa e o agente o usam."""
    u = urllib.parse.urlsplit(pdf_url)
    try:
        with urllib.request.urlopen(f"{app['url']}{u.path}?{u.query}", timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def _trocar(pdf_url: str, **novos) -> str:
    u = urllib.parse.urlsplit(pdf_url)
    q = dict(urllib.parse.parse_qsl(u.query)) | novos
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))


def test_emitir_nfse_pelo_mcp_devolve_pdf_url_que_abre_o_danfse_sem_login(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok()]
    nota = _mcp(app, "emitir_nfse", {"empresa_id": eid, "codigo_servico": "010101", "descricao": "Site", "valor": "450.00",
                                     "ref": "pdf-1"})["structuredContent"]
    assert nota["status"] == "emitida" and nota["pdf_url"].startswith("https://teste/conta/pdf/nfse/")
    st, corpo, cab = _abrir(app, nota["pdf_url"])
    assert st == 200 and corpo == PDF and cab["Content-Type"] == "application/pdf"
    assert cab["Content-Disposition"] == f'attachment; filename="NFSe-{nota["chave"]}.pdf"'
    assert "<nNFSe>" in pdfs[0]  # o PDF saiu do XML autorizado da NFS-e


def test_listar_notas_traz_pdf_url_so_na_emitida_e_null_na_recusada(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok(), sefin.Resposta(True, 400, {"erros": [{"Codigo": "E0312", "Descricao": "código inválido"}]})]
    _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1", "ref": "a"})
    _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1", "ref": "b"})
    notas = {n["ref"]: n for n in _mcp(app, "listar_notas", {"empresa_id": eid})["structuredContent"]["notas"]}
    assert notas["a"]["status"] == "emitida" and _abrir(app, notas["a"]["pdf_url"])[0] == 200
    assert notas["a"]["pdf_url_vence"] > 0
    assert notas["b"]["status"] == "recusada" and notas["b"]["pdf_url"] is None


def test_link_com_assinatura_alterada_ou_validade_esticada_da_403_e_nao_gera_pdf(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok()]
    _, nota = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1"})
    url = nota["pdf_url"]
    ass = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["ass"]
    for falso in (_trocar(url, ass=("0" if ass[0] != "0" else "1") + ass[1:]),
                  _trocar(url, ate=str(int(nota["pdf_url_vence"]) + 365 * 86400)),
                  _trocar(url, ass=""), url.split("?")[0]):
        st, corpo, _ = _abrir(app, falso)
        assert st == 403 and b"link_invalido" in corpo, falso
    assert pdfs == []  # nenhum pedido ao gerador de PDF com link falso


def test_link_de_uma_nota_nao_abre_outra_nota(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok("2" * 50), ok("3" * 50)]
    _, a = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1", "ref": "a"})
    _, b = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1", "ref": "b"})
    st, _, _ = _abrir(app, a["pdf_url"].replace(a["id"], b["id"]))
    assert st == 403
    st, _, _ = _abrir(app, a["pdf_url"].replace("/nfse/", "/nfe/"))  # o mesmo id como se fosse outro tipo de nota
    assert st == 403


def test_link_vencido_da_403_link_vencido(app, pdfs, monkeypatch):  # noqa: F811
    eid = _empresa(app)
    monkeypatch.setattr(pdf_link, "VALIDADE_S", -1)
    SefinFalsa.roteiro = [ok()]
    _, nota = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1"})
    st, corpo, _ = _abrir(app, nota["pdf_url"])
    assert st == 403 and b"link_vencido" in corpo and pdfs == []


def test_nota_cancelada_depois_do_link_nao_entrega_mais_o_pdf(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok()]
    _, nota = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1"})
    st, c = _api(app, "POST", f"/conta/empresas/{eid}/notas/{nota['id']}/cancelar", {"motivo": "Serviço não foi prestado"})
    assert st == 200 and c["status"] == "cancelada"
    assert _abrir(app, nota["pdf_url"])[0] == 404


def test_rota_publica_nunca_devolve_o_xml_da_nota(app, monkeypatch):  # noqa: F811
    # Se alguém trocar o gerador por algo que devolva o XML, o link público não pode ser o caminho para ele.
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok()]
    _, nota = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1"})
    monkeypatch.setattr(conta_web, "danfse", lambda xml, env: PDF)
    st, corpo, cab = _abrir(app, nota["pdf_url"])
    assert st == 200 and b"<NFSe" not in corpo and b"<?xml" not in corpo and cab["Content-Type"] == "application/pdf"
    for sufixo in ("xml", "dps"):  # e nenhum outro caminho sem login a partir do mesmo link
        u = nota["pdf_url"].replace(f"/nfse/{nota['id']}", f"/nfse/{nota['id']}/{sufixo}")
        assert _abrir(app, u)[0] == 403


def test_baixar_pdf_nfse_pelo_mcp_devolve_o_pdf_em_base64(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    SefinFalsa.roteiro = [ok()]
    _, nota = _api(app, "POST", f"/conta/empresas/{eid}/notas", {"codigo_servico": "010101", "descricao": "S", "valor": "1"})
    r = _mcp(app, "baixar_pdf_nfse", {"empresa_id": eid, "nota_id": nota["id"]})["structuredContent"]
    assert base64.b64decode(r["pdf_base64"]) == PDF and r["tamanho"] == len(PDF) and r["tipo"] == "application/pdf"
    assert r["arquivo"] == f"NFSe-{nota['chave']}.pdf" and r["pdf_url"].startswith("https://teste/conta/pdf/nfse/")


def test_baixar_pdf_de_nota_inexistente_ou_sem_chave_e_erro_de_ferramenta(app, pdfs):  # noqa: F811
    eid = _empresa(app)
    r = _mcp(app, "baixar_pdf_nfse", {"empresa_id": eid, "nota_id": "nota_inexistente"})
    assert r["isError"] and "nota_sem_xml" in r["content"][0]["text"]
    r = _mcp(app, "baixar_pdf_nfse", {"empresa_id": eid, "nota_id": "../eu"})
    assert r["isError"] and "nota_id" in r["content"][0]["text"]
    r = _mcp(app, "baixar_pdf_nfse", {"empresa_id": eid, "nota_id": "x"}, chave=False)
    assert r["isError"] and "Bearer" in r["content"][0]["text"]


def test_nfe_emitida_tambem_traz_pdf_url_do_danfe_e_baixar_pdf_nfe(app, pdfs):  # noqa: F811
    SefazFalsa.roteiro, SefazFalsa.enviadas, SefazFalsa.consultas, SefazFalsa.autorizadas = [aut("9")], [], [], {}
    eid = _empresa(app, 3304557)
    _api(app, "PUT", f"/conta/empresas/{eid}/nfe/cadastro", CADASTRO)
    st, nota = _api(app, "POST", f"/conta/empresas/{eid}/nfe", PEDIDO)
    assert st == 201 and nota["pdf_url"].startswith("https://teste/conta/pdf/nfe/")
    lista = _mcp(app, "listar_nfe", {"empresa_id": eid})["structuredContent"]["notas"]
    st, corpo, cab = _abrir(app, lista[0]["pdf_url"])
    assert st == 200 and corpo.startswith(b"%PDF") and cab["Content-Disposition"] == f'attachment; filename="NFe-{nota["chave"]}.pdf"'
    r = _mcp(app, "baixar_pdf_nfe", {"empresa_id": eid, "nota_id": nota["id"]})["structuredContent"]
    assert base64.b64decode(r["pdf_base64"]).startswith(b"%PDF")


def test_assinatura_presa_a_empresa_tipo_nota_e_validade():
    agora = 1_800_000_000
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(
        pdf_link.link("https://x", SEGREDO, "nfse", "emp_a", "nota_1", agora)["pdf_url"]).query))
    assert pdf_link.conferir(SEGREDO, "nfse", "emp_a", "nota_1", q["ate"], q["ass"], agora) == "ok"
    assert pdf_link.conferir(SEGREDO, "nfse", "emp_b", "nota_1", q["ate"], q["ass"], agora) == "invalido"
    assert pdf_link.conferir(SEGREDO, "nfe", "emp_a", "nota_1", q["ate"], q["ass"], agora) == "invalido"
    assert pdf_link.conferir(b"t" * 32, "nfse", "emp_a", "nota_1", q["ate"], q["ass"], agora) == "invalido"
    assert pdf_link.conferir(SEGREDO, "nfse", "emp_a", "nota_1", q["ate"], q["ass"], agora + pdf_link.VALIDADE_S + 1) == "vencido"
    # Assinatura forjada com validade passada: "invalido", nunca "vencido" (não confirma que a nota existe).
    assert pdf_link.conferir(SEGREDO, "nfse", "emp_a", "nota_1", "1", "0" * 64, agora) == "invalido"


def test_ferramentas_de_pdf_estao_no_mcp_e_descricoes_falam_do_pdf_url():
    import mcp
    por_nome = {f["name"]: f for f in mcp.CONTA_FERRAMENTAS}
    assert {"baixar_pdf_nfse", "baixar_pdf_nfe"} <= set(por_nome)
    for nome in ("emitir_nfse", "listar_notas", "emitir_nfe", "listar_nfe"):
        assert "pdf_url" in por_nome[nome]["description"], nome
