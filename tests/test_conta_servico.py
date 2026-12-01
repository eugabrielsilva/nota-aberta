"""Conta de serviço: criada por quem administra, só com chave de API, e nunca alcançável pelo login do Google."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
import conta_servico
import contas
from contas import Erro


@pytest.fixture()
def c(tmp_path):
    return contas.Contas(tmp_path / "nota.db", b"s" * 32)


def test_criar_imprime_uma_chave_que_autentica_a_conta_de_servico(c, capsys):
    assert conta_servico.main(["criar", "james-negocio"], c) == 0
    chave = capsys.readouterr().out.strip()
    assert chave.startswith("na_")
    u = c.conta_de_servico("james-negocio")
    assert c.servicos() == [{"id": u["id"], "nome": "james-negocio", "criado": u["criado"], "chaves": 1}]


def test_mesmo_nome_devolve_a_mesma_conta_e_nao_duplica(c):
    assert c.conta_de_servico("james-negocio")["id"] == c.conta_de_servico("james-negocio")["id"]
    assert len(c.servicos()) == 1


def test_login_do_google_nao_alcanca_conta_de_servico(c):
    c.conta_de_servico("james-negocio")
    with pytest.raises(Erro) as e:
        c.entrar_google({"sub": "servico:james-negocio", "email": "x@y.com", "verificado": True})
    assert e.value.codigo == "conta_de_servico"


def test_nome_de_servico_fora_do_formato_recusa(c):
    with pytest.raises(Erro):
        c.conta_de_servico("James Negocio")


def test_revogar_tira_a_chave(c, capsys):
    conta_servico.main(["criar", "james-negocio"], c)
    capsys.readouterr()
    prefixo = c.chaves(c.conta_de_servico("james-negocio")["id"])[0]["prefixo"]
    assert conta_servico.main(["revogar", "james-negocio", prefixo], c) == 0
    assert c.servicos()[0]["chaves"] == 0


def test_servico_da_chave_so_reconhece_chave_de_conta_de_servico(c):
    servico = c.conta_de_servico("james-negocio")
    assert c.servico_da_chave(c.criar_chave(servico["id"], "ponte")) == servico["id"]
    gente = c.entrar_google({"sub": "g9", "email": "ana@exemplo.com", "verificado": True})
    assert c.servico_da_chave(c.criar_chave(gente["id"], "minha")) is None
    assert c.servico_da_chave("na_falsa") is None
    assert c.servico_da_chave("") is None
