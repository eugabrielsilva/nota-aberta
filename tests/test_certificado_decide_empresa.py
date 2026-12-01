"""O certificado A1 decide a empresa (ordem do Thiago, 30/11: "be water, my friend").

Caso real: a contadora (conta com a R CUNHA FEITOZA) subiu o A1 da MARIA K. DE S. PEREIRA no quadro da R CUNHA, sem ter
clicado em "Adicionar". A tela recusava com "o certificado é do CNPJ X, não do Y" e ela travou. Agora o certificado vai
para a empresa dele (criada, vinculada pela prova ou já na conta), e nunca para a empresa errada."""
from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_conta_web
from test_conta_web import _api
from test_contas import CNPJ, MESTRA, SENHA, fazer_pfx

import contas

MARIA = "21015633000143"
app = test_conta_web.app  # a fixture do servidor de teste, com o mesmo nome


@pytest.fixture()
def c(tmp_path):
    return contas.Contas(tmp_path / "nota.db", b"s" * 32)


def _login(c, sub, email):
    return c.entrar_google({"sub": sub, "email": email, "verificado": True})


def _contadora_com_rcunha(c):
    a = _login(c, "ga", "contadora@exemplo.com")
    return a, c.cadastrar_empresa(a["id"], CNPJ, "R CUNHA FEITOZA", 4205407)


def _b64(pfx):
    return base64.b64encode(pfx).decode()


def test_certificado_de_outra_empresa_no_quadro_errado_cria_a_empresa_certa(c):
    a, rcunha = _contadora_com_rcunha(c)
    r = c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    assert r["acao"] == "criada" and r["empresa"]["cnpj"] == MARIA
    assert r["empresa"]["razao"] == "EMPRESA TESTE LTDA"  # razão vem do titular do certificado ("RAZAO:CNPJ")
    assert "adicionamos essa empresa e guardamos o certificado nela" in r["mensagem"]
    assert sorted(e["cnpj"] for e in c.empresas(a["id"])) == sorted([CNPJ, MARIA])
    assert c.empresa(a["id"], r["empresa_id"])["certificado"]["titular"].endswith(MARIA)


def test_certificado_de_outra_empresa_nunca_e_gravado_na_empresa_errada(c):
    a, rcunha = _contadora_com_rcunha(c)
    c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    assert c.empresa(a["id"], rcunha["id"])["certificado"] is None
    assert c.bd.execute("select count(*) from certificados where empresa_id = ?", (rcunha["id"],)).fetchone()[0] == 0


def test_certificado_de_outra_empresa_ja_na_conta_vai_para_ela_sem_duplicar(c):
    a, rcunha = _contadora_com_rcunha(c)
    maria = c.cadastrar_empresa(a["id"], MARIA, "MARIA", 4205407)
    r = c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    assert r["acao"] == "ja_na_conta" and r["empresa_id"] == maria["id"] and r["falta"] == []
    assert c.empresa(a["id"], maria["id"])["certificado"] and not c.empresa(a["id"], rcunha["id"])["certificado"]
    assert c.bd.execute("select count(*) from empresas").fetchone()[0] == 2


def test_certificado_de_empresa_de_outra_conta_vincula_pela_prova(c):
    dona = _login(c, "gd", "maria@exemplo.com")
    maria = c.cadastrar_empresa(dona["id"], MARIA, "MARIA", 4205407)
    a, rcunha = _contadora_com_rcunha(c)
    r = c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    assert r["acao"] == "vinculada" and r["empresa_id"] == maria["id"]
    assert sorted(c.usuarios_da_empresa(maria["id"])) == sorted([dona["id"], a["id"]])
    assert c.bd.execute("select count(*) from empresas where cnpj = ?", (MARIA,)).fetchone()[0] == 1


def test_sem_certificado_valido_do_cnpj_nao_entra_em_empresa_de_outra_conta(c):
    dona = _login(c, "gd", "maria@exemplo.com")
    maria = c.cadastrar_empresa(dona["id"], MARIA, "MARIA", 4205407)
    a, rcunha = _contadora_com_rcunha(c)
    for pfx, senha in ((fazer_pfx(MARIA, dias=(-30, -1)), SENHA), (fazer_pfx(MARIA), "senha-errada")):
        with pytest.raises(contas.Erro) as err:
            c.guardar_certificado(a["id"], rcunha["id"], pfx, senha, MESTRA)
        assert err.value.status == 422
    for pfx, senha in ((fazer_pfx(MARIA, dias=(-30, -1)), SENHA), (fazer_pfx(MARIA), "senha-errada")):
        with pytest.raises(contas.Erro):
            c.adicionar_pelo_certificado(a["id"], pfx, senha, MESTRA)
    assert c.usuarios_da_empresa(maria["id"]) == [dona["id"]]
    assert c.bd.execute("select count(*) from certificados").fetchone()[0] == 0


def test_chave_restrita_a_uma_empresa_nao_cria_outra_pelo_certificado(c):
    a, rcunha = _contadora_com_rcunha(c)
    with pytest.raises(contas.Erro) as err:
        c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA), SENHA, MESTRA, seguir_o_certificado=False)
    assert err.value.status == 422 and MARIA in err.value.mensagem
    assert [e["cnpj"] for e in c.empresas(a["id"])] == [CNPJ]


def test_empresa_sem_municipio_guarda_o_certificado_pede_o_municipio_e_completa_pelo_formulario(c):
    a = _login(c, "ga", "contadora@exemplo.com")
    r = c.adicionar_pelo_certificado(a["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    assert r["falta"] == ["municipio_ibge"] and "município" in r["mensagem"]
    with pytest.raises(contas.Erro) as err:  # não emite com município 0 (a DPS sairia com cLocEmi inválido)
        c.abrir_certificado(a["id"], r["empresa_id"], MESTRA)
    assert err.value.codigo == "falta_municipio"
    e = c.cadastrar_empresa(a["id"], MARIA, "MARIA K DE S PEREIRA", 2304400, "mei")
    assert e["id"] == r["empresa_id"] and e["municipio_ibge"] == 2304400 and e["regime"] == "mei"
    assert e["certificado"]  # o certificado guardado continua lá: ninguém sobe de novo
    assert c.abrir_certificado(a["id"], e["id"], MESTRA)[1] == SENHA
    with pytest.raises(contas.Erro) as err:  # completa uma vez só; depois é o 409 de sempre
        c.cadastrar_empresa(a["id"], MARIA, "MARIA", 2304400)
    assert err.value.codigo == "cnpj_ja_cadastrado"


def test_adicionar_empresa_so_pelo_certificado(app):
    corpo = {"pfx_base64": _b64(fazer_pfx(MARIA)), "senha": SENHA, "municipio_ibge": 2304400}
    st, r = _api(app, "POST", "/conta/empresas/pelo-certificado", corpo)
    assert st == 201 and r["acao"] == "criada" and r["falta"] == [] and r["empresa"]["municipio_ibge"] == 2304400
    assert [e["cnpj"] for e in _api(app, "GET", "/conta/eu")[1]["empresas"]] == [MARIA]
    st, r = _api(app, "POST", "/conta/empresas/pelo-certificado", corpo)  # de novo: guarda de novo, não duplica
    assert st == 200 and r["acao"] == "ja_na_conta"


def test_quadro_errado_pela_api_responde_com_a_empresa_certa_sem_devolver_a_senha(app):
    app["assinaturas"]["ana@exemplo.com"] = [{"link": "lnk_pro", "acesso": True, "status": "active"}]
    _, emp = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "R CUNHA", "municipio_ibge": 4205407})
    st, r = _api(app, "POST", f"/conta/empresas/{emp['id']}/certificado", {"pfx_base64": _b64(fazer_pfx(MARIA)), "senha": SENHA})
    assert st == 201 and r["acao"] == "criada" and r["empresa"]["cnpj"] == MARIA
    assert r["mensagem"].startswith("Esse certificado é da EMPRESA TESTE LTDA")
    assert SENHA not in str(r)


def test_certificado_de_outra_empresa_respeita_o_limite_do_plano(app):
    _, emp = _api(app, "POST", "/conta/empresas", {"cnpj": CNPJ, "razao": "R CUNHA", "municipio_ibge": 4205407})
    st, r = _api(app, "POST", f"/conta/empresas/{emp['id']}/certificado", {"pfx_base64": _b64(fazer_pfx(MARIA)), "senha": SENHA})
    assert st == 402 and r["erro"]["codigo"] == "limite_empresas"
    assert app["c"].bd.execute("select count(*) from certificados").fetchone()[0] == 0


# --- Prova de posse de verdade: cadeia ICP-Brasil (achado de 30/11/2026) --------------------------------------------

def test_certificado_autoassinado_com_cnpj_alheio_nao_entra_pelo_quadro_de_outra_empresa(c):
    dona = _login(c, "gd", "maria@exemplo.com")
    maria = c.cadastrar_empresa(dona["id"], MARIA, "MARIA", 4205407)
    c.guardar_certificado(dona["id"], maria["id"], fazer_pfx(MARIA), SENHA, MESTRA)
    antes = c.bd.execute("select pfx_cifrado from certificados where empresa_id = ?", (maria["id"],)).fetchone()[0]
    a, rcunha = _contadora_com_rcunha(c)
    with pytest.raises(contas.Erro) as e:
        c.guardar_certificado(a["id"], rcunha["id"], fazer_pfx(MARIA, autoassinado=True), SENHA, MESTRA)
    assert e.value.codigo == "certificado_sem_icp"
    assert c.usuarios_da_empresa(maria["id"]) == [dona["id"]]
    depois = c.bd.execute("select pfx_cifrado from certificados where empresa_id = ?", (maria["id"],)).fetchone()[0]
    assert antes == depois  # o certificado da dona não foi trocado pelo falso


def test_certificado_autoassinado_com_cnpj_alheio_nao_entra_direto_na_empresa(c):
    dona = _login(c, "gd", "maria@exemplo.com")
    maria = c.cadastrar_empresa(dona["id"], MARIA, "MARIA", 4205407)
    estranho = _login(c, "gx", "estranho@exemplo.com")
    with pytest.raises(contas.Erro) as e:
        c.guardar_certificado(estranho["id"], maria["id"], fazer_pfx(MARIA, autoassinado=True), SENHA, MESTRA)
    assert e.value.codigo == "certificado_sem_icp"
    with pytest.raises(contas.Erro):
        c.adicionar_pelo_certificado(estranho["id"], fazer_pfx(MARIA, autoassinado=True), SENHA, MESTRA)
    assert c.usuarios_da_empresa(maria["id"]) == [dona["id"]]


def test_cadeia_icp_fecha_com_o_intermediario_do_pacote_quando_o_pfx_vem_sem_ele():
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import (
        BestAvailableEncryption,
        pkcs12,
    )
    from cryptography.x509.oid import NameOID

    import certificado
    agora = dt.datetime.now(dt.timezone.utc)

    def ac(nome, emissor_nome, chave_emissor, chave):
        return (x509.CertificateBuilder().subject_name(nome).issuer_name(emissor_nome).public_key(chave.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(agora - dt.timedelta(days=1))
                .not_valid_after(agora + dt.timedelta(days=900))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(chave_emissor, hashes.SHA256()))
    kr, ki, kf = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(3))
    nr = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Raiz")])
    ni = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AC SAFEWEB de teste")])
    raiz, inter = ac(nr, nr, kr, kr), ac(ni, nr, kr, ki)
    folha = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"X:{MARIA}")]))
             .issuer_name(ni).public_key(kf.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(agora - dt.timedelta(days=1)).not_valid_after(agora + dt.timedelta(days=365))
             .sign(ki, hashes.SHA256()))
    pfx = pkcs12.serialize_key_and_certificates(b"x", kf, folha, None, BestAvailableEncryption(SENHA.encode()))
    assert certificado.cadeia_icp(pfx, SENHA, raizes=[raiz], intermediarias=[]) is False  # como 14 dos 28 reais
    assert certificado.cadeia_icp(pfx, SENHA, raizes=[raiz], intermediarias=[inter]) is True


def test_imagem_leva_as_raizes_e_os_intermediarios_icp_que_a_trava_le():
    linha = next(x for x in (Path(__file__).resolve().parents[1] / "Dockerfile").read_text().splitlines()
                 if x.startswith("COPY *.py"))
    assert "icp-brasil-raizes.pem" in linha and "icp-brasil-intermediarias.pem" in linha
