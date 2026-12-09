import derinlik


def _mesafe(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def test_statik_kamera_sabit():
    yol = derinlik.kamera_yolu("static", (0, -5, 1.5), (0, 0, 1.5), 10)
    assert len(yol) == 10 and all(k == (0, -5, 1.5) for k, _ in yol)


def test_push_in_yaklasir_pull_back_uzaklasir():
    ic = derinlik.kamera_yolu("slow push-in", (0, -5, 1.5), (0, 0, 1.5), 12)
    geri = derinlik.kamera_yolu("pull back", (0, -5, 1.5), (0, 0, 1.5), 12)
    assert _mesafe(ic[-1][0], ic[-1][1]) < 5 < _mesafe(geri[-1][0], geri[-1][1])
    assert ic[0][0] == (0, -5, 1.5)


def test_pan_hedefi_doner_konum_sabit():
    yol = derinlik.kamera_yolu("pan", (0, -5, 1.5), (0, 0, 1.5), 8)
    assert yol[-1][0] == (0, -5, 1.5) and yol[-1][1] != (0, 0, 1.5)
    assert abs(_mesafe(yol[-1][0], yol[-1][1]) - 5) < 1e-6


def test_kare_sayilari():
    assert derinlik.grup_kare_sayisi(8) == 193
    assert derinlik.plan_kare_sayisi(3) == 24


def test_rehber_ekle_sablonda_calisir():
    import copy
    import json
    from pathlib import Path

    sablon = json.loads((Path(derinlik.__file__).parent / "workflows" / "ltx_ref_api.json").read_text(encoding="utf-8"))
    wf = derinlik.rehber_ekle(copy.deepcopy(sablon), "rehber.mp4", 1.0)
    assert wf["rehber"]["class_type"] == "LTXAddVideoICLoRAGuide" and wf["rehber_video"]["inputs"]["file"] == "rehber.mp4"
    assert wf["rehber_kirp"]["class_type"] == "LTXVCropGuides"
    # UNET'in tüm tüketicileri IC-LoRA'ya bağlanmış olmalı
    unet = next(k for k, v in wf.items() if v["class_type"] == "UNETLoader")
    kalan = [k for k, v in wf.items() if k != "ic_lora" for d in v["inputs"].values() if d == [unet, 0]]
    assert kalan == []
