"""Cadastro nosso: vários logins do Google da mesma pessoa viram uma coisa só (ordem do Thiago, 30/11).

Roda DENTRO do pod (o banco é o disco dele), por quem administra; sem tela para o cliente:

    /venv/bin/python cadastro.py vincular <usu_a> <usu_b>        # junta os dois logins num cadastro (idempotente)
    /venv/bin/python cadastro.py ver <usu>                       # logins do cadastro e empresas que eles veem
    /venv/bin/python cadastro.py separar <usu>                   # inversa: o login volta a ser um cadastro sozinho
    /venv/bin/python cadastro.py vincular-empresa <usu> <emp>    # suporte: dá o vínculo sem o certificado
    /venv/bin/python cadastro.py sair-empresa <usu> <emp>        # inversa do anterior (a última conta não sai)

Logins do mesmo cadastro enxergam as empresas uns dos outros e o plano pago num e-mail vale para todos.
"""
from __future__ import annotations

import json
import os
import sys

import contas


def main(argv: list[str], c: contas.Contas | None = None) -> int:
    c = c or contas.Contas(os.environ["NOTA_DB"], os.environ["NOTA_SEGREDO_SESSAO"].encode())
    try:
        if argv[:1] == ["vincular"] and len(argv) == 3:
            saida = c.vincular_cadastro(argv[1], argv[2])
        elif argv[:1] == ["separar"] and len(argv) == 2:
            saida = c.separar_cadastro(argv[1])
        elif argv[:1] == ["ver"] and len(argv) == 2:
            saida = {"logins": c.cadastro_de(argv[1]),
                     "empresas": [{"id": e["id"], "razao": e["razao"]} for e in c.empresas(argv[1])]}
        elif argv[:1] == ["vincular-empresa"] and len(argv) == 3:
            saida = c.vincular_empresa(argv[1], argv[2])
        elif argv[:1] == ["sair-empresa"] and len(argv) == 3:
            saida = c.sair_da_empresa(argv[1], argv[2])
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except contas.Erro as e:
        print(json.dumps({"erro": e.codigo, "mensagem": e.mensagem}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(saida, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
