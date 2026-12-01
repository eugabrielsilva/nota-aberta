"""Os erros dos logs de produção da Nota Aberta (72 h até 30/11/2026, 101 tracebacks), um teste por causa.

1. 48x `AttributeError: 'Porta' object has no attribute 'command'`: a conexão ficava ociosa até o `timeout` antes do
   PRIMEIRO pedido; o `handle_one_request` da biblioteca pega o TimeoutError e chama `log_error`, que caía no nosso
   `log_message`, e ele lia `self.command`/`self.path`, que só existem depois que uma linha de pedido foi lida.
2. 55x TimeoutError, 43x BrokenPipeError, 1x ConnectionResetError: cliente que desliga ou conexão keep-alive ociosa.
   Não é erro nosso e virava traceback de 10 linhas no `handle_error` padrão do socketserver.
3. 1x `sqlite3.InterfaceError: bad parameter or other API misuse`: threads do servidor usando a MESMA conexão SQLite
   ao mesmo tempo (as leituras não passavam por trava nenhuma). Reproduzido aqui antes do conserto: 7 erros por rodada,
   entre eles `fetchone()` devolvendo None para um usuário que existe.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
import contas
import servidor
import uso as uso_mod


class PortaRapida(servidor.Porta):
    timeout = 0.3  # o de produção é 30 s; o caminho do código é o mesmo


@pytest.fixture()
def porta_rapida():
    srv = servidor.ServidorFila(("127.0.0.1", 0), PortaRapida)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_conexao_ociosa_antes_do_primeiro_pedido_nao_gera_traceback(porta_rapida, capsys):
    with socket.create_connection(("127.0.0.1", porta_rapida.server_port)) as s:
        time.sleep(1.0)  # passa do timeout sem mandar nada: o servidor encerra a conexão
        s.settimeout(2)
        assert s.recv(10) == b""
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "AttributeError" not in err
    assert len(err.strip().splitlines()) <= 1, err


def test_conexao_cortada_antes_do_metodo_nao_gera_traceback(porta_rapida, capsys):
    # Linha de pedido pela metade e o cliente some: o servidor não pode cair em self.command inexistente.
    with socket.create_connection(("127.0.0.1", porta_rapida.server_port)) as s:
        s.sendall(b"GE")
    time.sleep(1.0)
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "AttributeError" not in err


@pytest.mark.parametrize("erro", [BrokenPipeError(32, "Broken pipe"), ConnectionResetError(104, "reset"),
                                  ConnectionAbortedError(103, "aborted"), TimeoutError("timed out")])
def test_cliente_que_desliga_vira_uma_linha_e_nao_traceback(erro, capsys):
    srv = servidor.ServidorFila(("127.0.0.1", 0), servidor.Porta, bind_and_activate=False)
    try:
        raise erro
    except OSError:
        srv.handle_error(None, ("203.0.113.9", 5555))
    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert len(err.strip().splitlines()) == 1
    assert type(erro).__name__ in err
    assert "203.0.113.9" not in err  # sem IP no log, como o resto da porta


def test_erro_de_verdade_da_aplicacao_continua_com_traceback(capsys):
    srv = servidor.ServidorFila(("127.0.0.1", 0), servidor.Porta, bind_and_activate=False)
    try:
        raise ValueError("bug nosso")
    except ValueError:
        srv.handle_error(None, ("127.0.0.1", 5555))
    err = capsys.readouterr().err
    assert "Traceback" in err and "ValueError: bug nosso" in err


def _em_paralelo(alvos: list) -> list[str]:
    erros: list[str] = []

    def rodar(f):
        try:
            f()
        except Exception as e:  # noqa: BLE001 (o teste junta todo erro de thread para mostrar)
            erros.append(repr(e))

    ts = [threading.Thread(target=rodar, args=(f,)) for f in alvos]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return erros


def test_leituras_concorrentes_na_mesma_conexao_nao_quebram(tmp_path):
    c = contas.Contas(tmp_path / "n.db", b"s" * 32)
    u = c.entrar_google({"verificado": True, "email": "a@b.c", "sub": "1", "nome": "A"})
    sessao = c.emitir_sessao(u["id"])

    def ler():
        for _ in range(1500):
            achado = c.usuario_da_sessao(sessao)
            assert achado and achado["id"] == u["id"], "usuário existente sumiu numa leitura concorrente"

    def escrever(i):
        def f():
            for j in range(150):
                c.criar_chave(u["id"], f"k{i}-{j}")
        return f

    erros = _em_paralelo([ler] * 8 + [escrever(0), escrever(1)])
    assert erros == []
    assert len(c.chaves(u["id"])) == 300


def test_painel_de_uso_le_enquanto_o_despejo_grava_sem_quebrar(tmp_path):
    relogio = [1_800_000_000.0]
    u = uso_mod.Uso(tmp_path / "uso.db", b"s" * 32, relogio=lambda: relogio[0])

    def gravar():
        for i in range(300):
            u.registrar("GET", "/", 200, 5.0, {"user-agent": "Mozilla/5.0"}, f"10.0.0.{i % 200}")
            u.despejar()

    def ler():
        for _ in range(300):
            u.estatisticas()

    assert _em_paralelo([gravar, gravar, ler, ler, ler]) == []
