"""O painel em uma página por cliente (30/11/2026): travas que o telefone com a contadora da Farias & Xerez deixou.

Ela subiu o certificado da MARIA no quadro da R CUNHA e pôs no tomador o CNPJ da própria empresa que emite. A página
do cliente deixa a empresa emissora fixa; estes testes impedem que o seletor volte ou que o aviso suma do código."""
from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
HTML = (WEB / "painel.html").read_text(encoding="utf-8")
JS = (WEB / "painel.js").read_text(encoding="utf-8")


def _form(id_):
    return re.search(rf'<form id="{id_}".*?</form>', HTML, re.DOTALL).group(0)


def test_formulario_de_nota_nao_tem_seletor_de_empresa_onde_a_contadora_escolhia_a_errada():
    for f in ("f-emitir", "f-nfe", "f-cert"):
        assert 'name="empresa"' not in _form(f), f
    assert 'id="nfe-empresa"' not in HTML


def test_pagina_do_cliente_tem_endereco_proprio_para_o_voltar_do_navegador_funcionar():
    assert "#empresa/" in JS and 'addEventListener("hashchange"' in JS
    for aba in ("emitir", "notas", "dados", "certificado"):
        assert f'id="aba-{aba}"' in HTML and f'data-aba="{aba}"' in HTML


def test_tomador_igual_ao_emissor_avisa_na_tela_antes_do_servidor_recusar():
    corpo = re.search(r"function conferirTomador\(final\) \{.*?\n\}", JS, re.DOTALL).group(0)
    assert "d === EMP.cnpj" in corpo and "erroCampo(f.doc" in corpo


def test_nota_com_valor_fiscal_pede_confirmacao_com_valor_emissor_e_tomador():
    corpo = re.search(r'\$\("#f-emitir"\)\.onsubmit = .*?\n\};', JS, re.DOTALL).group(0)
    assert 'ambiente === "producao"' in corpo and "resumoNota(" in corpo
    resumo = re.search(r"function resumoNota.*?\n\}", JS, re.DOTALL).group(0)
    assert "brl(valor)" in resumo and "EMP.razao" in resumo


def test_painel_nao_usa_estilo_inline_que_a_csp_da_pagina_bloqueia():
    # CSP_PAGINA tem style-src 'self': atributo style= no HTML ou no innerHTML seria descartado em silêncio.
    assert not re.search(r"\sstyle=", HTML)
    assert not re.search(r"\sstyle=", JS)
    assert '<link rel="stylesheet" href="painel.css">' in HTML and (WEB / "painel.css").is_file()
