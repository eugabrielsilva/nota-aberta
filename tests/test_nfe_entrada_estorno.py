"""NF-e de entrada própria (tpNF 0) que anula uma NF-e de saída autorizada fora das 24 h do cancelamento.

Nasceu das NF-e 8 e 13 da filial de Palhoça (série 7, 11/2026): a mercadoria saiu pela matriz no Rio. SEFAZ falsa: nada
aqui fala com a SEFAZ de verdade."""
from __future__ import annotations

import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_contas import CNPJ, MESTRA, SENHA, fazer_pfx
from test_conta_web import _api, _mcp, app  # noqa: F401 (app é fixture)
from test_nfe import CADASTRO, END_RJ, PEDIDO, SefazFalsa, amb, arvore, aut, lxml, venda  # noqa: F401 (amb é fixture)

import contas
import nfe

N = {"n": nfe.NS}
# Chave real da NF-e 4/7 de Palhoça (a do teste do evento de cancelamento): DV conferido pela SEFAZ.
CHAVE_SC = "42261167520388000203550070000000041235384874"
# O que o contador indicou para as notas 8 e 13 de Palhoça (30/11). O código não fixa: chega como parâmetro.
CFOP, NATUREZA = "1949", "Estorno de NF-e não cancelada no prazo legal"
# Destinatário na mesma UF do emitente (RJ, no cadastro de teste): CFOP de entrada interna, 1xxx.
PEDIDO_UF = PEDIDO | {"ref": "pedido-rj", "destinatario": PEDIDO["destinatario"] | {
    "cep": "20000000", "logradouro": "Rua A", "numero": "1", "municipio_ibge": "3304557", "municipio": "Rio de Janeiro", "uf": "RJ"}}


class SefazSituacao(SefazFalsa):
    """Consulta que pode dizer "cancelada" (cancelamento feito por fora) para uma chave."""
    canceladas: set = set()

    def consultar(self, chave):
        if chave in SefazSituacao.canceladas:
            SefazFalsa.consultas.append(chave)
            return nfe.Retorno(True, cstat="101", motivo="Cancelamento de NF-e homologado")
        return super().consultar(chave)


def entrada(**kw) -> nfe.Venda:
    itens = [nfe.Item("SKU1", "Bolsa", "42022210", D(2), D("150.00"), cfop=CFOP),
             nfe.Item("SKU2", "Carteira", "42023100", D(1), D("49.90"), cfop=CFOP)]
    base = {"entrada": True, "referenciadas": (CHAVE_SC,), "itens": itens, "natureza": NATUREZA,
            "destinatario": nfe.Destinatario("07954480000179", "Cliente", END_RJ),
            "pagamentos": [nfe.Pagamento("sem_pagamento", D(0))]}
    return venda(**(base | kw))


# --------------------------------------------------------------------------------------------- montagem (nfe.py)

def test_nota_de_entrada_sai_com_tpnf_0_finnfe_informado_nfref_da_chave_e_cfop_de_entrada():
    _, xml = nfe.montar(entrada(finalidade="4"))
    t = arvore(xml)
    assert t.findtext(".//n:ide/n:tpNF", namespaces=N) == "0"
    assert t.findtext(".//n:ide/n:finNFe", namespaces=N) == "4"
    assert t.findtext(".//n:ide/n:NFref/n:refNFe", namespaces=N) == CHAVE_SC
    assert [c.text for c in t.findall(".//n:det/n:prod/n:CFOP", namespaces=N)] == [CFOP, CFOP]
    # NFref fecha a ide (ordem do XSD): é o último filho.
    assert lxml.QName(t.find(".//n:ide", namespaces=N)[-1]).localname == "NFref"


def test_nota_de_saida_continua_com_tpnf_1_finnfe_1_e_sem_nfref():
    _, xml = nfe.montar(venda())
    assert "<tpNF>1</tpNF>" in xml and "<finNFe>1</finNFe>" in xml and "NFref" not in xml


def test_entrada_com_cfop_de_saida_ou_sem_cfop_e_recusada_antes_da_sefaz():
    for cfop in ("5102", "6102", ""):
        itens = [nfe.Item("SKU1", "Bolsa", "42022210", D(1), D("10.00"), cfop=cfop)]
        with pytest.raises(nfe.NfeInvalida, match="CFOP de entrada"):
            nfe.montar(entrada(itens=itens))


def test_entrada_de_fora_da_uf_com_cfop_de_dentro_e_recusada():
    itens = [nfe.Item("SKU1", "Bolsa", "42022210", D(1), D("10.00"), cfop=CFOP)]
    with pytest.raises(nfe.NfeInvalida, match="não combina"):  # emitente RJ, destinatário SC: entrada de fora é 2xxx
        nfe.montar(entrada(itens=itens, destinatario=nfe.Destinatario("07954480000179", "Cliente", nfe.Endereco(
            "Praça XV", "S/N", "Centro", "4205407", "Florianópolis", "SC", "88010400"))))


def test_devolucao_sem_chave_referenciada_ou_com_chave_de_dv_errado_e_recusada():
    with pytest.raises(nfe.NfeInvalida, match="devolução"):
        nfe.montar(entrada(finalidade="4", referenciadas=()))
    with pytest.raises(nfe.NfeInvalida, match="referenciada inválida"):
        nfe.montar(entrada(referenciadas=(CHAVE_SC[:-1] + "0",)))
    with pytest.raises(nfe.NfeInvalida, match="finalidade"):
        nfe.montar(entrada(finalidade="2"))


def test_nota_de_entrada_assinada_passa_no_xsd_oficial_da_nfelib():
    import nfelib
    from cryptography.hazmat.primitives.serialization import pkcs12
    xsd = Path(nfelib.__file__).parent / "nfe/schemas/v4_0/nfe_v4.00.xsd"
    if not xsd.exists():
        pytest.skip("nfelib sem o XSD da NF-e 4.00")
    _, xml = nfe.montar(entrada(finalidade="4"))
    chave_priv, cert, _ = pkcs12.load_key_and_certificates(fazer_pfx(), SENHA.encode())
    schema = lxml.XMLSchema(lxml.parse(str(xsd)))
    assert schema.validate(arvore(nfe.assinar(xml, chave_priv, cert))), schema.error_log


# --------------------------------------------------------------------------------------------- emissor

@pytest.fixture()
def saida(amb):  # noqa: F811
    c, em, u, e = amb
    SefazSituacao.canceladas = set()
    em.fabrica_sefaz = SefazSituacao
    em.salvar_cadastro(u, e, CADASTRO)
    SefazFalsa.roteiro = [aut("333260001074257")]
    n = em.emitir(u, e, PEDIDO_UF, limite_mes=None, mestra=MESTRA)
    assert n["status"] == "emitida"
    return em, u, e, n


def _estornar(saida, **kw):
    em, u, e, n = saida
    args = {"chave_referenciada": n["chave"], "cfop": CFOP, "natureza": NATUREZA} | kw
    return em.entrada_estorno(u, e, limite_mes=None, mestra=MESTRA, **args)


def test_estorno_copia_itens_valores_e_destinatario_da_referenciada_com_tpnf_0_e_nfref(saida):
    em, u, e, n = saida
    SefazFalsa.roteiro = [aut("333260001074999")]
    r = _estornar(saida)
    assert r["status"] == "emitida" and r["numero"] == n["numero"] + 1  # mesma série, número seguinte
    orig, novo = arvore(SefazFalsa.enviadas[0]), arvore(SefazFalsa.enviadas[1])
    assert novo.findtext(".//n:ide/n:tpNF", namespaces=N) == "0" and novo.findtext(".//n:ide/n:finNFe", namespaces=N) == "1"
    assert novo.findtext(".//n:ide/n:NFref/n:refNFe", namespaces=N) == n["chave"]
    assert {c.text for c in novo.findall(".//n:det/n:prod/n:CFOP", namespaces=N)} == {CFOP}
    for campo in ("vProd", "vFrete", "vNF"):
        assert novo.findtext(f".//n:ICMSTot/n:{campo}", namespaces=N) == orig.findtext(f".//n:ICMSTot/n:{campo}", namespaces=N)
    for campo in ("cProd", "NCM", "qCom", "vUnCom", "vProd"):
        assert ([x.text for x in novo.findall(f".//n:det/n:prod/n:{campo}", namespaces=N)]
                == [x.text for x in orig.findall(f".//n:det/n:prod/n:{campo}", namespaces=N)])
    assert novo.findtext(".//n:dest/n:CNPJ", namespaces=N) == orig.findtext(".//n:dest/n:CNPJ", namespaces=N)
    assert novo.findtext(".//n:pag/n:detPag/n:tPag", namespaces=N) == "90"
    assert n["chave"] in novo.findtext(".//n:infCpl", namespaces=N)
    # Repetir não emite uma segunda anulação da mesma chave.
    assert _estornar(saida)["id"] == r["id"] and len(SefazFalsa.enviadas) == 2


def test_chave_de_outra_empresa_ou_desconhecida_e_recusada_sem_falar_com_a_sefaz(saida):
    em, u, e, n = saida
    with pytest.raises(contas.Erro) as x:
        _estornar(saida, chave_referenciada=CHAVE_SC)  # nota de outro CNPJ (a filial de Palhoça)
    assert x.value.codigo == "referenciada_nao_encontrada"
    c = em.c
    outra = c.cadastrar_empresa(u, "11222333000181", "Outra", 3304557, "simples")
    c.guardar_certificado(u, outra["id"], fazer_pfx(), SENHA, MESTRA)
    with pytest.raises(contas.Erro) as x:  # a chave existe, mas é da primeira empresa
        em.entrada_estorno(u, outra["id"], chave_referenciada=n["chave"], cfop=CFOP, natureza=NATUREZA,
                           limite_mes=None, mestra=MESTRA)
    assert x.value.codigo == "referenciada_nao_encontrada"
    assert len(SefazFalsa.enviadas) == 1 and SefazFalsa.consultas == []


def test_referenciada_nao_autorizada_aqui_ou_cancelada_na_sefaz_e_recusada(saida):
    em, u, e, n = saida
    SefazSituacao.canceladas.add(n["chave"])  # cancelada por fora: anular de novo seria estorno em dobro
    with pytest.raises(contas.Erro) as x:
        _estornar(saida)
    assert x.value.codigo == "referenciada_nao_autorizada" and len(SefazFalsa.enviadas) == 1
    em._salvar_sem_aviso(n["id"], status="recusada")
    with pytest.raises(contas.Erro) as x:
        _estornar(saida)
    assert x.value.codigo == "referenciada_nao_autorizada" and len(SefazFalsa.enviadas) == 1


@pytest.mark.parametrize("cfop", ["5102", "6202", "1", "19490", "", "x949"])
def test_cfop_de_saida_ou_fora_do_formato_e_recusado_antes_da_sefaz(saida, cfop):
    with pytest.raises(contas.Erro) as x:
        _estornar(saida, cfop=cfop)
    assert x.value.codigo == "cfop_invalido" and len(SefazFalsa.enviadas) == 1


def test_natureza_e_obrigatoria_e_producao_nao_referencia_nota_de_teste(saida):
    with pytest.raises(contas.Erro) as x:
        _estornar(saida, natureza=" ")
    assert x.value.codigo == "natureza_obrigatoria"
    em = saida[0]
    em.producao = True
    with pytest.raises(contas.Erro) as x:
        _estornar(saida, ambiente="producao")
    assert x.value.codigo == "referenciada_de_teste" and len(SefazFalsa.enviadas) == 1


def test_ambiente_homologacao_e_o_mesmo_que_teste_e_finalidade_4_vai_no_xml(saida):
    SefazFalsa.roteiro = [aut("2")]
    r = _estornar(saida, ambiente="homologacao", finalidade="4")
    assert r["status"] == "emitida" and not r["producao"]
    assert "<tpAmb>2</tpAmb>" in SefazFalsa.enviadas[1] and "<finNFe>4</finNFe>" in SefazFalsa.enviadas[1]


def test_rota_http_e_mcp_da_entrada_em_producao_pedem_confirmar(app):  # noqa: F811
    _, emp = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "Loja", "municipio_ibge": 3304557})
    corpo = {"chave_referenciada": "3" * 44, "cfop": CFOP, "natureza": NATUREZA, "ambiente": "producao"}
    st, r = _api(app, "POST", f"/conta/empresas/{emp['id']}/nfe/entrada-estorno", corpo)
    assert st == 422 and r["erro"]["codigo"] == "confirmacao_necessaria"
    assert _mcp(app, "emitir_nfe_entrada_estorno", {"empresa_id": emp["id"], **corpo})["isError"]
    st, r = _api(app, "POST", f"/conta/empresas/{emp['id']}/nfe/entrada-estorno", corpo | {"ambiente": "teste"})
    assert st == 404 and r["erro"]["codigo"] == "referenciada_nao_encontrada"
