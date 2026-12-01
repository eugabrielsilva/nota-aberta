"""James Contador (contador.py) com um modelo falso roteirizado: nenhuma chamada paga, nenhuma nota de verdade."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
import contador
import contas


def _uso(entrada=1000, saida=200):
    return NS(input_tokens=entrada, output_tokens=saida, cache_creation_input_tokens=0, cache_read_input_tokens=0)


def _texto(t, stop="end_turn"):
    return NS(content=[NS(type="text", text=t)], stop_reason=stop, usage=_uso())


def _ferramenta(nome, args, id_="tu_1"):
    return NS(content=[NS(type="tool_use", id=id_, name=nome, input=args)], stop_reason="tool_use", usage=_uso())


class Falso:
    def __init__(self, roteiro):
        self.roteiro, self.pedidos = list(roteiro), []
        self.beta = NS(messages=NS(create=self._criar))

    def _criar(self, **kw):
        self.pedidos.append(kw)
        r = self.roteiro.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture()
def c(tmp_path):
    return contas.Contas(tmp_path / "n.db", b"s" * 32)


def _contador(c, roteiro, **env):
    falso = Falso(roteiro)
    return contador.Contador(c, env={"NOTA_CONTADOR_TETO_USD": "10", **env}, cliente=falso), falso


PESSOA = [{"papel": "pessoa", "texto": "quanto dá de CBS num serviço de 1000?"}]


def test_consulta_roda_a_ferramenta_e_o_numero_vem_do_motor_nao_do_modelo(c):
    vistos = []
    chamar = lambda m, api, d: vistos.append(api) or (200, {"aliquotaReferencia": 0.9})
    ct, falso = _contador(c, [_ferramenta("aliquotas_referencia", {"data": "2026-11-27"}), _texto("A CBS de referência é 0,9%.")])
    r = ct.responder("usu_1", PESSOA, conta=None, chamar=chamar)
    assert r["texto"] == "A CBS de referência é 0,9%." and r["pendentes"] == []
    assert vistos and "aliquota" in vistos[0]
    resultado = falso.pedidos[1]["messages"][-1]["content"][0]
    assert resultado["type"] == "tool_result" and "0.9" in resultado["content"] and resultado["is_error"] is False


def test_emissao_nunca_roda_pelo_modelo_vira_acao_para_a_pessoa_confirmar(c):
    chamadas = []
    conta = lambda *a: chamadas.append(a) or (201, {"status": "emitida"})
    args = {"empresa_id": "emp_1", "codigo_servico": "010101", "descricao": "Site", "valor": "1000", "ambiente": "producao"}
    ct, _ = _contador(c, [_ferramenta("emitir_nfse", args), _texto("Toque em Confirmar para emitir.")])
    r = ct.responder("usu_1", PESSOA, conta=conta, chamar=None)
    assert chamadas == []  # nada foi ao governo
    assert r["pendentes"][0]["nome"] == "emitir_nfse" and "COM VALOR FISCAL" in r["pendentes"][0]["resumo"]
    ct.confirmar("emitir_nfse", r["pendentes"][0]["args"], conta)
    assert chamadas and chamadas[0][1] == "/conta/empresas/emp_1/notas"


def test_confirmar_so_aceita_acao_de_escrita_conhecida(c):
    ct, _ = _contador(c, [])
    with pytest.raises(contas.Erro) as e:
        ct.confirmar("apagar_tudo", {}, lambda *a: (200, {}))
    assert e.value.codigo == "acao_invalida"


def test_teto_do_dia_bloqueia_antes_de_chamar_o_modelo(c):
    ct, falso = _contador(c, [], NOTA_CONTADOR_TETO_USD="0.001")
    ct._anotar(contador._hoje(), "outro", 0, 0.002)
    with pytest.raises(contas.Erro) as e:
        ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    assert e.value.codigo == "teto_do_dia" and falso.pedidos == []


def test_limite_de_mensagens_por_pessoa_por_dia(c):
    ct, falso = _contador(c, [_texto("oi")], NOTA_CONTADOR_MSGS_DIA="1")
    ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    with pytest.raises(contas.Erro) as e:
        ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    assert e.value.codigo == "limite_de_mensagens" and len(falso.pedidos) == 1


def test_custo_de_cada_ida_ao_modelo_entra_no_livro_do_dia(c):
    ct, _ = _contador(c, [_texto("oi")])
    r = ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    esperado = (1000 * 4.0 + 200 * 20.0) / 1e6  # Opus 5.5: US$ 4 entrada, 20 saída por milhão
    assert r["custo_usd"] == pytest.approx(esperado) and ct._uso(contador._hoje())[0] == pytest.approx(esperado)


def test_modelo_fora_da_tabela_conta_pelo_pior_preco_nunca_zero():
    assert contador.custo_usd("modelo-novo", _uso(1_000_000, 0)) == contador.PIOR[0]


def test_recusa_do_modelo_vira_resposta_educada_e_nao_quebra(c):
    ct, _ = _contador(c, [NS(content=[], stop_reason="refusal", usage=_uso())])
    assert "Não posso ajudar" in ct.responder("usu_1", PESSOA, conta=None, chamar=None)["texto"]


def test_sem_chave_da_anthropic_o_contador_fica_desligado(c):
    ct = contador.Contador(c, env={})
    assert ct.ligado() is False
    with pytest.raises(contas.Erro) as e:
        ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    assert e.value.status == 503


def test_ferramentas_do_contador_sao_as_do_mcp_e_sistema_fixo_para_o_cache(c):
    ct, falso = _contador(c, [_texto("oi")])
    ct.responder("usu_1", PESSOA, conta=None, chamar=None, contexto="hoje: 2026-11-27")
    pedido = falso.pedidos[0]
    import mcp
    assert [t["name"] for t in pedido["tools"]] == [f["name"] for f in mcp.FERRAMENTAS + mcp.CONTA_FERRAMENTAS
                                                    if f["name"] not in contador.FORA_DO_CONTADOR]
    assert pedido["system"] == contador.SISTEMA and "2026-11-27" not in pedido["system"]  # data fica fora do prefixo
    assert pedido["messages"][-1]["content"].endswith("hoje: 2026-11-27")
    assert pedido["fallbacks"] == "default" and pedido["model"] == "claude-opus-5-5"


def test_historico_que_comeca_pelo_james_ou_termina_nele_e_tratado(c):
    ct, falso = _contador(c, [_texto("oi")])
    ct.responder("usu_1", [{"papel": "james", "texto": "Olá"}] + PESSOA, conta=None, chamar=None)
    assert falso.pedidos[0]["messages"][0]["role"] == "user"
    with pytest.raises(contas.Erro):
        ct.responder("usu_1", [{"papel": "james", "texto": "Olá"}], conta=None, chamar=None)


class ChaveRecusada(Exception):
    """Faz o papel do anthropic.AuthenticationError (401), que é o que a chave revogada do cofre dava em 27/11."""


def test_falha_da_api_vira_502_e_nao_gasta_a_mensagem_do_dia(c):
    ct, _ = _contador(c, [ChaveRecusada("invalid x-api-key")], NOTA_CONTADOR_MSGS_DIA="1")
    with pytest.raises(contas.Erro) as e:
        ct.responder("usu_1", PESSOA, conta=None, chamar=None)
    assert e.value.status == 502 and e.value.codigo == "contador_indisponivel"
    assert "x-api-key" not in e.value.mensagem
    ct._cliente.roteiro.append(_texto("Oi."))  # a mesma pessoa ainda tem a mensagem do dia
    assert ct.responder("usu_1", PESSOA, conta=None, chamar=None)["texto"] == "Oi."


def test_pdf_em_base64_nunca_entra_no_contexto_do_modelo():
    # ~100 KB de base64 por nota gastariam o teto do dia; a pessoa já tem o pdf_url na lista.
    nomes = [t["name"] for t in contador.ferramentas()]
    assert "baixar_pdf_nfse" not in nomes and "baixar_pdf_nfe" not in nomes and "listar_notas" in nomes
    chamou = []
    texto, erro = contador._executar("baixar_pdf_nfse", {"empresa_id": "e", "nota_id": "n"},
                                     lambda *a: chamou.append(a) or (200, {}), None)
    assert erro and "pdf_url" in texto and chamou == []
