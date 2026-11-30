import pytest

import yollar


def test_ortam_degiskeni_once_gelir(tmp_path, monkeypatch):
    sahte = tmp_path / "blender"
    sahte.write_text("")
    monkeypatch.setenv("BLENDER_YOLU", str(sahte))
    assert yollar.blender() == sahte


def test_bulunamayinca_degiskeni_soyler(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDER_YOLU", str(tmp_path / "yok"))
    with pytest.raises(RuntimeError, match="BLENDER_YOLU"):
        yollar.blender()


def test_font_adaylari(tmp_path, monkeypatch):
    monkeypatch.delenv("BALONCUK_FONTU", raising=False)
    sahte = tmp_path / "font.ttf"
    sahte.write_text("")
    monkeypatch.setattr(yollar, "FONT_ADAYLARI", [str(tmp_path / "yok.ttf"), str(sahte)])
    assert yollar.baloncuk_fontu() == sahte


def test_comfy_model_kok(monkeypatch):
    monkeypatch.delenv("COMFY_MODEL_KOK", raising=False)
    assert yollar.comfy_model_kok() == yollar.COMFY_MODEL_KOK
    monkeypatch.setenv("COMFY_MODEL_KOK", "/root/m")
    import ses_uret
    assert "/root/m/checkpoints/ace_step" in ses_uret.kurulum_komutu()
