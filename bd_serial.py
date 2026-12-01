"""Uma conexão SQLite dividida entre as threads do servidor, com cada uso serializado.

O servidor é um ThreadingHTTPServer (uma thread por conexão) e `Contas`/`Uso` abrem UMA conexão com
`check_same_thread=False`. Isso só desliga a checagem: o módulo sqlite3 não serializa nada. Duas threads usando a
mesma conexão ao mesmo tempo dividem o cache de statements, e uma faz `reset`/`bind` no statement que a outra está
lendo. Medido em produção (30/11) e reproduzido em teste: `sqlite3.InterfaceError: bad parameter or other API misuse`
e, pior, `fetchone()` devolvendo `None` para um usuário que existe (a pessoa "cai" da sessão sem motivo).

Em vez de espalhar `with trava` por todo método de todo módulo que usa `c.bd` (contas, emissor, emissor_nfe,
contador, conta_web), a conexão inteira passa por aqui: cada `execute` roda e LÊ AS LINHAS dentro da trava, e devolve
um resultado já materializado; ninguém fica com um cursor vivo na conexão compartilhada fora da trava. `with bd:`
segura a trava pela transação inteira (a trava é reentrante, então os `execute` lá dentro passam).
"""
from __future__ import annotations

import sqlite3
import threading


class Resultado:
    """O que um cursor devolveria, já lido: fetchone/fetchall/fetchmany, iteração, rowcount, lastrowid, description."""

    __slots__ = ("_linhas", "_pos", "description", "lastrowid", "rowcount")

    def __init__(self, cur: sqlite3.Cursor):
        self._linhas = cur.fetchall()
        self._pos = 0
        self.rowcount, self.lastrowid, self.description = cur.rowcount, cur.lastrowid, cur.description

    def fetchone(self):
        if self._pos >= len(self._linhas):
            return None
        self._pos += 1
        return self._linhas[self._pos - 1]

    def fetchmany(self, n: int = 1) -> list:
        fatia = self._linhas[self._pos:self._pos + n]
        self._pos += len(fatia)
        return fatia

    def fetchall(self) -> list:
        resto = self._linhas[self._pos:]
        self._pos = len(self._linhas)
        return resto

    def __iter__(self):
        while (linha := self.fetchone()) is not None:
            yield linha


class ConexaoSerial:
    """Envolve uma sqlite3.Connection; o resto dos atributos (row_factory, total_changes...) passa direto."""

    def __init__(self, conexao: sqlite3.Connection):
        object.__setattr__(self, "_con", conexao)
        object.__setattr__(self, "trava", threading.RLock())

    def execute(self, sql: str, parametros=()) -> Resultado:
        with self.trava:
            return Resultado(self._con.execute(sql, parametros))

    def executemany(self, sql: str, sequencia) -> Resultado:
        with self.trava:
            return Resultado(self._con.executemany(sql, sequencia))

    def executescript(self, script: str) -> Resultado:
        with self.trava:
            return Resultado(self._con.executescript(script))

    def __enter__(self):
        self.trava.acquire()
        try:
            self._con.__enter__()
        except BaseException:
            self.trava.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            return self._con.__exit__(*exc)
        finally:
            self.trava.release()

    def __getattr__(self, nome):
        return getattr(self._con, nome)

    def __setattr__(self, nome, valor):
        setattr(self._con, nome, valor)


def conectar(caminho: str, **kw) -> ConexaoSerial:
    """sqlite3.connect para dividir entre threads: `check_same_thread=False` sempre, e o uso serializado."""
    return ConexaoSerial(sqlite3.connect(caminho, check_same_thread=False, **kw))
