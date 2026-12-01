"""O app Android (apps/sistemas/nota-aberta-app/android), o servidor e o app de iPhone combinam: pacote, esquema da volta
do login, host, links do PDF/XML da nota e o cálculo do desafio (PKCE). Um nome trocado de um lado só deixa o login sem
voltar ao app, e isso só apareceria no celular. A ficha das lojas (loja/ficha.json) cabe nos limites de cada campo."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
import app_nativo

APP = AQUI.parent / "nota-aberta-app"
AND = APP / "android/app"
MANIFESTO = AND / "src/main/AndroidManifest.xml"
REGRAS = AND / "src/main/java/io/genesisinnovation/notaaberta/Regras.java"
NS = "{http://schemas.android.com/apk/res/android}"


def _host() -> str:
    url = json.loads((APP / "capacitor.config.json").read_text())["server"]["url"]
    return re.match(r"https://([^/]+)$", url).group(1)


def _const(nome: str) -> str:
    return re.search(rf'static final String {nome} = "([^"]+)";', REGRAS.read_text()).group(1)


def test_volta_do_login_no_manifesto_e_o_esquema_que_o_servidor_usa():
    filtros = ET.parse(MANIFESTO).getroot().iter("intent-filter")
    dados = [(d.get(NS + "scheme"), d.get(NS + "host")) for f in filtros for d in f.iter("data")]
    assert dados == [(app_nativo.esquema(_host()), "entrar")]


def test_regras_java_apontam_para_o_mesmo_host_esquema_e_volta_do_servidor_e_do_iphone():
    assert _const("HOST") == _host()
    assert _const("ESQUEMA") == app_nativo.esquema(_host())
    assert _const("VOLTA") == app_nativo.VOLTA
    assert _const("INICIO_LOGIN") == "/entrar/google"
    swift = (APP / "ios/App/App/AppDelegate.swift").read_text()
    padrao_ios = re.search(r'ARQUIVO_DA_NOTA = try! NSRegularExpression\(pattern: "([^"]+)"\)', swift).group(1)
    padrao_and = re.search(r'ARQUIVO_DA_NOTA = Pattern.compile\("([^"]+)"\)', REGRAS.read_text()).group(1)
    assert padrao_and == padrao_ios  # o teste do iPhone confere esse padrão contra os links do painel


def test_bilhete_com_o_desafio_do_vetor_do_app_entra_no_servidor():
    # O mesmo vetor do RFC 7636 que o RegrasTest.java confere no lado do app: se os dois cálculos divergirem, um falha.
    verificador = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    desafio = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b"=").decode() == desafio
    teste = (AND / "src/test/java/io/genesisinnovation/notaaberta/RegrasTest.java").read_text()
    assert verificador in teste and desafio in teste
    segredo, agora = b"segredo-de-teste", time.time()
    bilhete = app_nativo.bilhete(segredo, "usr_1", desafio, agora)
    assert app_nativo.trocar(segredo, bilhete, verificador, agora) == "usr_1"


def test_pacote_android_e_o_bundle_do_iphone_e_do_capacitor():
    gradle = (AND / "build.gradle").read_text()
    app_id = json.loads((APP / "capacitor.config.json").read_text())["appId"]
    assert re.search(r'applicationId "([\w.]+)"', gradle).group(1) == app_id
    assert re.search(r'namespace = "([\w.]+)"', gradle).group(1) == app_id
    assert json.loads((APP / "loja/ficha.json").read_text())["app"]["pacote_android"] == app_id


def test_app_android_so_pede_internet():
    # Permissão sem uso derruba a revisão da Play (e assusta quem instala): o certificado entra pelo seletor do sistema.
    raiz = ET.parse(MANIFESTO).getroot()
    assert [p.get(NS + "name") for p in raiz.iter("uses-permission")] == ["android.permission.INTERNET"]
    assert raiz.find("application").get(NS + "allowBackup") == "false"


def test_chave_de_assinatura_nunca_entra_no_git():
    proibidos = [p for p in APP.rglob("*") if p.suffix in {".jks", ".keystore", ".p12", ".pfx"}
                 and "node_modules" not in p.parts and "build" not in p.parts]
    assert proibidos == []
    gradle = (AND / "build.gradle").read_text()
    assert 'System.getenv("NA_KEYSTORE")' in gradle and "storePassword \"" not in gradle


def test_ficha_das_lojas_cabe_nos_limites_de_cada_campo():
    f = json.loads((APP / "loja/ficha.json").read_text())
    apple, play = f["apple"], f["play"]
    limites = [(apple["nome"], 30), (apple["subtitulo"], 30), (apple["palavras_chave"], 100),
               (apple["texto_promocional"], 170), (apple["descricao"], 4000), (apple["novidades"], 4000),
               (play["nome"], 30), (play["descricao_curta"], 80), (play["descricao_longa"], 4000)]
    for texto, teto in limites:
        assert 0 < len(texto) <= teto, (texto[:40], len(texto), teto)
    assert "Face ID" not in play["descricao_longa"]  # no Android a trava por biometria ainda não existe
    assert play["seguranca_dos_dados"]["url_exclusao_conta"].startswith(f["app"]["privacidade"])


def test_politica_de_privacidade_tem_a_ancora_de_apagar_conta_que_a_ficha_cita():
    html = (APP / "loja/privacidade.html").read_text()
    assert 'id="apagar"' in html and "<script" not in html
    assert json.loads((APP / "loja/ficha.json").read_text())["app"]["privacidade"] in html


def test_icones_android_e_da_loja_sao_os_do_gerador():
    import subprocess
    r = subprocess.run([sys.executable, str(APP / "icone.py"), "--conferir"], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    for p in ["android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png", "loja/play-icone-512.png",
              "loja/play-destaque-1024x500.png"]:
        assert (APP / p).exists(), p
