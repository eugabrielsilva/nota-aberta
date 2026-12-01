"""Contas de serviço: outro produto da casa (ex.: james-negocio) chamando a Nota Aberta pela ponte interna.

Roda DENTRO do pod (o banco é o disco dele), por quem administra:

    /venv/bin/python conta_servico.py criar james-negocio     # cria (ou reaproveita) a conta e imprime UMA chave nova
    /venv/bin/python conta_servico.py listar                  # contas de serviço e quantas chaves cada uma tem
    /venv/bin/python conta_servico.py revogar james-negocio <prefixo>

A chave sai só na saída padrão, para ir direto ao cofre (`| factory secret set <projeto> NOTA_ABERTA_TOKEN --from-stdin`),
nunca para a tela. Conta de serviço não entra pelo Google (contas.PREFIXO_SERVICO). Volta: `revogar`.
"""
from __future__ import annotations

import json
import os
import sys

import contas


def main(argv: list[str], c: contas.Contas | None = None) -> int:
    c = c or contas.Contas(os.environ["NOTA_DB"], os.environ["NOTA_SEGREDO_SESSAO"].encode())
    if argv[:1] == ["criar"] and len(argv) == 2:
        u = c.conta_de_servico(argv[1])
        print(c.criar_chave(u["id"], f"ponte interna: {argv[1]}"))
        return 0
    if argv == ["listar"]:
        print(json.dumps(c.servicos(), ensure_ascii=False))
        return 0
    if argv[:1] == ["revogar"] and len(argv) == 3:
        u = c.conta_de_servico(argv[1])
        print(json.dumps({"revogadas": c.revogar_chave(u["id"], argv[2])}))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
