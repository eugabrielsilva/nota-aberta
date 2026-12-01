"""Inscrição estadual pela SEFAZ (Consulta Cadastro 4.00) com o A1 da própria empresa: o dono não digita IE. Grava só
com exatamente uma IE habilitada do CNPJ na UF; o resto vira situação com motivo, sem gravar e sem derrubar nada.
SEFAZ falsa: nenhum teste sai para a rede."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import ClassVar

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_contas import CNPJ, MESTRA, SENHA, fazer_pfx

import contas
import emissor_nfe
import nfe

FLORIPA, RIO = 4205407, 3304557


def inscricao(ie="257891234", cnpj=CNPJ, uf="SC", situacao="1", cmun="4205407"):
    return {"ie": ie, "ie_texto": ie, "cnpj": cnpj, "uf": uf, "situacao": situacao, "nome": "EMPRESA",
            "endereco": {"logradouro": "RUA DAS GAIVOTAS", "numero": "77", "complemento": "SALA 2", "bairro": "CENTRO",
                         "municipio_ibge": cmun, "municipio": "FLORIANOPOLIS", "cep": "88010400"}}


class SefazCadastroFalsa:
    resposta = nfe.Cadastro(True, cstat="111", motivo="Consulta cadastro com uma ocorrência", inscricoes=[inscricao()])
    chamadas: ClassVar[list] = []

    def __init__(self, *, uf, producao, pfx, senha):
        SefazCadastroFalsa.chamadas.append({"uf": uf, "producao": producao, "pfx_bytes": len(pfx)})

    def consultar_cadastro(self, cnpj):
        return SefazCadastroFalsa.resposta


def _amb(tmp_path, ibge=FLORIPA, cadastro=None):
    SefazCadastroFalsa.chamadas = []
    c = contas.Contas(tmp_path / "n.db", b"s" * 32)
    u = c.entrar_google({"sub": "g", "email": "a@b.com", "verificado": True})
    e = c.cadastrar_empresa(u["id"], CNPJ, "Empresa", ibge, "simples")
    c.guardar_certificado(u["id"], e["id"], fazer_pfx(), SENHA, MESTRA)
    em = emissor_nfe.EmissorNfe(c, producao=False, fabrica_sefaz=SefazCadastroFalsa)
    if cadastro:
        em.salvar_cadastro(u["id"], e["id"], cadastro)
    return em, u["id"], e["id"]


def _buscar(tmp_path, resposta, **kw):
    SefazCadastroFalsa.resposta = resposta
    em, u, e = _amb(tmp_path, **kw)
    return em.buscar_ie(u, e, MESTRA), em.cadastro(u, e)


def test_uma_ie_habilitada_grava_e_completa_so_o_endereco_vazio_e_o_cadastro_fica_pronto(tmp_path):
    r, cad = _buscar(tmp_path, nfe.Cadastro(True, cstat="111", inscricoes=[inscricao()]))
    assert (r["status"], r["ie"], r["gravou"], r["uf"]) == ("preenchida", "257891234", True, "SC")
    assert cad["ie"] == "257891234" and cad["pronto"] and cad["logradouro"] == "RUA DAS GAIVOTAS" and cad["cep"] == "88010400"
    assert SefazCadastroFalsa.chamadas == [{"uf": "SC", "producao": True, "pfx_bytes": len(fazer_pfx())}]


def test_varias_ies_habilitadas_recusa_e_nao_grava_nada(tmp_path):
    r, cad = _buscar(tmp_path, nfe.Cadastro(True, cstat="112", inscricoes=[inscricao("111"), inscricao("222")]))
    assert (r["status"], r["gravou"], r["ies"]) == ("varias_ie", False, ["111", "222"])
    assert cad["ie"] == "" and not cad["pronto"]


def test_ie_baixada_de_outro_cnpj_ou_de_outra_uf_nao_conta(tmp_path):
    lixo = [inscricao("111", situacao="0"), inscricao("222", cnpj="99999999000191"), inscricao("333", uf="PR")]
    r, cad = _buscar(tmp_path, nfe.Cadastro(True, cstat="112", inscricoes=lixo))
    assert (r["status"], r["gravou"]) == ("sem_ie_ativa", False) and cad["ie"] == ""


def test_cnpj_que_a_sefaz_nao_conhece_volta_o_motivo_sem_gravar(tmp_path):
    r, _ = _buscar(tmp_path, nfe.Cadastro(True, cstat="259", motivo="Rejeição: CNPJ da consulta não cadastrado como contribuinte na UF"))
    assert (r["status"], r["cstat"], r["gravou"]) == ("sefaz_recusou", "259", False) and "não cadastrado" in r["mensagem"]


def test_sefaz_muda_nao_grava_e_pede_para_tentar_de_novo(tmp_path):
    r, _ = _buscar(tmp_path, nfe.Cadastro(False))
    assert (r["status"], r["gravou"]) == ("sefaz_sem_resposta", False)


def test_uf_sem_consulta_cadastro_da_situacao_clara_sem_abrir_o_certificado_nem_chamar_a_sefaz(tmp_path):
    r, _ = _buscar(tmp_path, nfe.Cadastro(True, cstat="111", inscricoes=[inscricao(uf="RJ")]), ibge=RIO)
    assert (r["status"], r["uf"], r["gravou"]) == ("uf_sem_servico", "RJ", False) and "RJ" in r["mensagem"]
    assert SefazCadastroFalsa.chamadas == []


def test_ie_ja_preenchida_nao_e_trocada_nem_consulta_a_sefaz(tmp_path):
    cad = {"ie": "16445924", "logradouro": "Rua A", "numero": "1", "bairro": "Centro", "cep": "88010400", "municipio": "Florianópolis"}
    r, depois = _buscar(tmp_path, nfe.Cadastro(True, cstat="111", inscricoes=[inscricao()]), cadastro=cad)
    assert (r["status"], r["ie"], depois["ie"]) == ("ja_preenchida", "16445924", "16445924") and SefazCadastroFalsa.chamadas == []


def test_endereco_de_outro_municipio_nao_entra_no_cadastro_mas_a_ie_sim(tmp_path):
    r, cad = _buscar(tmp_path, nfe.Cadastro(True, cstat="111", inscricoes=[inscricao(cmun="4211900")]))
    assert r["status"] == "preenchida" and r["endereco_completado"] == [] and cad["logradouro"] == ""


def test_resposta_nunca_traz_o_certificado_nem_a_senha(tmp_path):
    r, _ = _buscar(tmp_path, nfe.Cadastro(True, cstat="111", inscricoes=[inscricao()]))
    texto = json.dumps(r)
    assert SENHA not in texto and base64.b64encode(fazer_pfx()).decode()[:40] not in texto


RET_SVRS = (b'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
            b'<soap:Body><nfeResultMsg xmlns="http://www.portalfiscal.inf.br/nfe/wsdl/CadConsultaCadastro4">'
            b'<retConsCad versao="2.00" xmlns="http://www.portalfiscal.inf.br/nfe"><infCons><verAplic>SVRS</verAplic>'
            b'<cStat>111</cStat><xMotivo>Consulta cadastro com uma ocorrencia</xMotivo><UF>SC</UF><CNPJ>12345678000195</CNPJ>'
            b'<dhCons>2026-11-24T10:00:00-03:00</dhCons><cUF>42</cUF><infCad><IE>257891234</IE><CNPJ>12345678000195</CNPJ>'
            b'<UF>SC</UF><cSit>1</cSit><indCredNFe>1</indCredNFe><indCredCTe>4</indCredCTe><xNome>EMPRESA</xNome>'
            b'<ender><xLgr>RUA X</xLgr><nro>1</nro><xBairro>CENTRO</xBairro><cMun>4205407</cMun><xMun>FLORIANOPOLIS</xMun>'
            b'<CEP>88010400</CEP></ender></infCad></infCons></retConsCad></nfeResultMsg></soap:Body></soap:Envelope>')


def test_sc_consulta_o_cadastro_da_svrs_com_conscad_2_00_e_le_a_ie_da_resposta():
    pedidos = []

    def transporte(endereco, corpo, cab):
        pedidos.append((endereco, corpo.decode(), cab["Content-Type"]))
        return RET_SVRS

    r = nfe.Sefaz(uf="SC", producao=True, pfx=b"x", senha="y", transporte=transporte).consultar_cadastro("12.345.678/0001-95")
    endereco, corpo, tipo = pedidos[0]
    assert endereco == "https://cad.svrs.rs.gov.br/ws/cadconsultacadastro/cadconsultacadastro4.asmx"
    assert "CadConsultaCadastro4/consultaCadastro" in tipo
    assert '<ConsCad xmlns="http://www.portalfiscal.inf.br/nfe" versao="2.00"><infCons><xServ>CONS-CAD</xServ><UF>SC</UF>' \
           "<CNPJ>12345678000195</CNPJ></infCons></ConsCad>" in corpo
    assert (r.alcancou, r.cstat, [i["ie"] for i in r.inscricoes], r.inscricoes[0]["situacao"]) == (True, "111", ["257891234"], "1")


def test_uf_sem_o_servico_nao_chama_ninguem():
    with pytest.raises(nfe.NfeInvalida):
        nfe.Sefaz(uf="RJ", producao=True, pfx=b"x", senha="y", transporte=lambda *a: pytest.fail("chamou")).consultar_cadastro(CNPJ)


def test_toda_uf_ou_tem_consulta_cadastro_por_https_ou_fica_de_fora_explicitamente():
    assert set(nfe.CADASTRO_URL) <= set(nfe.CUF)
    assert all(u.startswith("https://") for u in nfe.CADASTRO_URL.values())
    assert nfe.url_cadastro("SC") == nfe.CAD_SVRS and nfe.url_cadastro("MA") is None
