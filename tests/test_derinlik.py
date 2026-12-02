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
