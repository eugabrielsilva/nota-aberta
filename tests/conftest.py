

import pytest as _pytest


@_pytest.fixture(autouse=True)
def _raiz_icp_de_teste(tmp_path, monkeypatch):
    """A trava de cadeia ICP-Brasil (certificado.cadeia_icp) confia, nos testes, só na raiz de teste do test_contas."""
    from cryptography.hazmat.primitives.serialization import Encoding
    from test_contas import RAIZ_TESTE

    import certificado
    pem = tmp_path / "raiz-teste.pem"
    pem.write_bytes(RAIZ_TESTE[1].public_bytes(Encoding.PEM))
    monkeypatch.setattr(certificado, "RAIZES_ICP", pem)
    monkeypatch.setattr(certificado, "INTERMEDIARIAS_ICP", tmp_path / "sem-intermediarias.pem")
