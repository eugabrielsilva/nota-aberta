"""O DANFSe da Receita roda o commit da Portaria Cotec 342/2026 MAIS um patch nosso, versionado e testado (30/11/2026).

Estes testes prendem a origem rastreável: o commit oficial não muda por engano, o patch existe e mexe só no que diz, e
o Dockerfile o aplica com `git apply` (que falha o build se não aplicar) e roda `go test ./...` antes de compilar.
Com `DANFSE_CHECKOUT=<clone do repo oficial no commit>` no ambiente, confere também que o patch aplica de verdade.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
PATCH = AQUI / "danfse" / "0001-ambiente-gerador-e-lei-12741-simples.patch"
COMMIT = "8d79e6b2f7fad6375340afcb51c85ed370c64a14"


def _estagio_danfse() -> str:
    docker = (AQUI / "Dockerfile").read_text(encoding="utf-8")
    inicio = docker.index(" AS danfse")
    return docker[inicio:docker.index("\nFROM ", inicio)]


def test_danfse_compilado_continua_sendo_o_commit_registrado_na_portaria():
    assert f"ARG DANFSE_COMMIT={COMMIT}" in _estagio_danfse()


def test_patch_existe_e_mexe_so_nos_dois_defeitos_e_nos_testes():
    texto = PATCH.read_text(encoding="utf-8")
    arquivos = set(re.findall(r"^diff --git a/(\S+) ", texto, re.MULTILINE))
    codigo = {a for a in arquivos if not a.endswith("_test.go")}
    assert codigo == {"internal/domain/presentation/danfse_format.go", "internal/domain/models/models.go",
                      "internal/service/danfse_tax_totals.go"}
    assert any(a.endswith("_test.go") for a in arquivos)  # o patch traz os testes Go do que muda
    # Os dois textos que o patch existe para mudar, conferidos contra o leiaute (TSAmbGeradorNFSe) e o pedido.
    assert '+\t\t"2": "Sistema Nacional da NFS-e",' in texto and '-\t\t"2": "Ambiente de Homologação",' in texto
    assert "PTotTribSN" in texto and "Simples Nacional)" in texto


def test_dockerfile_aplica_o_patch_e_roda_os_testes_go_antes_do_build():
    estagio = _estagio_danfse()
    assert f"COPY danfse/{PATCH.name} " in estagio
    estagio = estagio[estagio.index("\nRUN "):]  # só os comandos: o comentário do estágio também cita `git apply`
    checkout, aplica = estagio.index("git checkout -q FETCH_HEAD"), estagio.index("git apply")
    testa, compila = estagio.index("go test ./..."), estagio.index("go build")
    assert checkout < aplica < testa < compila
    # Tudo encadeado por &&: um patch que não aplica ou um teste vermelho derruba o build, não passa em silêncio.
    trecho = estagio[checkout:compila]
    assert ";" not in trecho and "|| true" not in trecho


def test_texto_da_issue_para_a_receita_esta_junto_do_patch():
    issue = (AQUI / "danfse" / "ISSUE-receita.md").read_text(encoding="utf-8")
    assert "ambGer" in issue and "pTotTribSN" in issue and COMMIT[:7] in issue


@pytest.mark.skipif(not os.environ.get("DANFSE_CHECKOUT"), reason="sem clone do repo oficial (DANFSE_CHECKOUT)")
def test_patch_aplica_no_commit_oficial():
    pasta = os.environ["DANFSE_CHECKOUT"]
    head = subprocess.run(["git", "-C", pasta, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert head == COMMIT
    r = subprocess.run(["git", "-C", pasta, "apply", "--check", str(PATCH)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
