"""O app de iPhone (apps/sistemas/nota-aberta-app) e o servidor combinam: Bundle ID, esquema da volta do login, host e
caminho do botão de login. Um nome trocado de um lado só deixa o login sem voltar ao app, e isso só apareceria no
celular, depois de um build de 10 minutos no Codemagic."""
from __future__ import annotations

import json
import plistlib
import re
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AQUI))
import app_nativo

APP = AQUI.parent / "nota-aberta-app"
IOS = APP / "ios/App"
RAIZ = AQUI.parents[2]


def _host() -> str:
    url = json.loads((APP / "capacitor.config.json").read_text())["server"]["url"]
    return re.match(r"https://([^/]+)$", url).group(1)


def test_esquema_do_info_plist_e_o_que_o_servidor_usa_na_volta_do_login():
    info = plistlib.loads((IOS / "App/Info.plist").read_bytes())
    esquemas = [s for t in info["CFBundleURLTypes"] for s in t["CFBundleURLSchemes"]]
    assert esquemas == [app_nativo.esquema(_host())]


def test_appdelegate_aponta_para_o_mesmo_host_esquema_e_volta_do_servidor():
    swift = (IOS / "App/AppDelegate.swift").read_text()
    assert f'let HOST = "{_host()}"' in swift
    assert f'let ESQUEMA = "{app_nativo.esquema(_host())}"' in swift
    assert f'let VOLTA = "{app_nativo.VOLTA}"' in swift
    # o botão do painel leva a /entrar/google: é esse clique que o app desvia para a janela segura
    assert '"/entrar/google"' in swift and 'href="/entrar/google"' in (AQUI / "web/painel.html").read_text()


def test_bundle_id_do_xcode_e_o_criado_na_apple_e_o_do_codemagic():
    pbx = (IOS / "App.xcodeproj/project.pbxproj").read_text()
    bundle = json.loads((APP / "capacitor.config.json").read_text())["appId"]
    assert set(re.findall(r"PRODUCT_BUNDLE_IDENTIFIER = ([\w.]+);", pbx)) == {bundle}
    asc = (RAIZ / "apps/sistemas/james-negocio-app/ios/ferramentas/asc.py").read_text()
    assert f'"bundle": "{bundle}"' in asc
    assert f"BUNDLE_ID: {bundle}" in (RAIZ / "codemagic.yaml").read_text()


def test_app_so_pede_a_permissao_que_usa_o_face_id():
    # Texto de permissão sem uso é motivo de recusa na revisão da Apple; o certificado A1 entra pelo app Arquivos.
    info = plistlib.loads((IOS / "App/Info.plist").read_bytes())
    assert [k for k in info if k.endswith("UsageDescription")] == ["NSFaceIDUsageDescription"]
    swift = (IOS / "App/AppDelegate.swift").read_text()
    assert "LAContext()" in swift and "deviceOwnerAuthentication," in swift  # senha do aparelho de reserva


def test_links_de_pdf_e_xml_do_painel_caem_na_visualizacao_nativa():
    # O app desvia para o QuickLook só o que casa com ARQUIVO_DA_NOTA: um link novo no painel fora do padrão abriria
    # o arquivo dentro do WebView, sem voltar e sem compartilhar.
    swift = (IOS / "App/AppDelegate.swift").read_text()
    padrao = re.search(r'ARQUIVO_DA_NOTA = try! NSRegularExpression\(pattern: "([^"]+)"\)', swift).group(1)
    js = (AQUI / "web/painel.js").read_text()
    links = re.findall(r'href="(\$\{base\}/\$\{esc\(n\.id\)\}/(?:pdf|xml)|/conta/empresas/\$\{esc\(eid\)\}/notas/\$\{esc\(n\.id\)\}/(?:pdf|dps))"', js)
    assert len(links) == 4, links
    base_nfe = "/conta/empresas/emp_1/nfe"
    for link in links:
        caminho = link.replace("${base}", base_nfe).replace("${esc(eid)}", "emp_1").replace("${esc(n.id)}", "nota_1")
        assert re.fullmatch(padrao, caminho), caminho
    assert not re.fullmatch(padrao, "/conta/empresas/emp_1/notas/nota_1/cancelar")


def test_icone_da_loja_e_o_que_o_gerador_desenha():
    import subprocess
    r = subprocess.run([sys.executable, str(APP / "icone.py"), "--conferir"], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
