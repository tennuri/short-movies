"""Modülleri gerçek bir modelle uçtan uca dener (varsayılan: kimi-k3.1-pro).

Adımlar (her biri çıktısını kimi_*.json olarak kaydeder, doğrulayıcıdan geçirir):
  1. Screenplay LLM: S01 ve S04 sahnelerini yazar (S04'e S03'ün sonu verilir).
     Doğrulayıcı hata bulursa bir düzeltme turu yapılır.
  2. Tür modülü: S01–S04'ün türünü saptar, üretim ayarlarına çevirir.
  3. Shot list: modelin yazdığı S04'ü planlara böler.

    python canli_test.py                 # hepsi
    python canli_test.py --adim 1        # yalnızca screenplay
    python canli_test.py --saglayici deepseek
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dogrula_sahne import dogrula_sahne
from llm import sor_json
from prompt_olustur import screenplay_mesajlari
import shot_list
import tur_sapta

KLASOR = Path(__file__).parent
kayitlar: list[dict] = []


def _oku(ad: str) -> dict:
    return json.loads((KLASOR / ad).read_text(encoding="utf-8"))


def _yaz(ad: str, veri: dict) -> None:
    (KLASOR / ad).write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")


def _rapor(baslik: str, hatalar: list[str], uyarilar: list[str], bilgi: dict) -> None:
    kayitlar.append({"adim": baslik, "hata": len(hatalar), "uyari": len(uyarilar), **bilgi})
    durum = "GEÇTİ" if not hatalar else "REDDEDİLDİ"
    print(f"\n[{baslik}] {durum}  ({bilgi['sure_sn']} sn, girdi {bilgi['girdi_token']}, "
          f"çıktı {bilgi['cikti_token']}, düşünme {bilgi['dusunme_token']})")
    for h in hatalar:
        print(f"   HATA   {h}")
    for u in uyarilar:
        print(f"   UYARI  {u}")


def sahne_yaz(plan, sahne_id, profiller, onceki, saglayici) -> dict:
    m = screenplay_mesajlari(plan, sahne_id, profiller, onceki_sahne=onceki)
    sahne, bilgi = sor_json(m["system"], m["user"], saglayici)
    _yaz(f"kimi_sahne_{sahne_id}.json", sahne)
    hatalar, uyarilar = dogrula_sahne(sahne, plan)
    _rapor(f"screenplay {sahne_id}", hatalar, uyarilar, bilgi)
    if hatalar:
        m = screenplay_mesajlari(plan, sahne_id, profiller, onceki_sahne=onceki, duzeltme=sahne)
        sahne, bilgi = sor_json(m["system"], m["user"], saglayici)
        _yaz(f"kimi_sahne_{sahne_id}_duzeltme.json", sahne)
        hatalar, uyarilar = dogrula_sahne(sahne, plan)
        _rapor(f"screenplay {sahne_id} düzeltme turu", hatalar, uyarilar, bilgi)
    return sahne


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adim", type=int, nargs="*", default=[1, 2, 3])
    ap.add_argument("--saglayici", default="deepseek")
    args = ap.parse_args(argv)

    plan = _oku("ornek_bolum_plani.json")
    profiller = _oku("ornek_ses_profilleri.json")
    sahneler = {"S02": _oku("ornek_sahne_S02.json"), "S03": _oku("cikti_S03.json")}

    try:
        if 1 in args.adim:
            sahneler["S01"] = sahne_yaz(plan, "S01", profiller, None, args.saglayici)
            sahneler["S04"] = sahne_yaz(plan, "S04", profiller, sahneler["S03"], args.saglayici)
        else:
            for sid in ("S01", "S04"):
                p = KLASOR / f"kimi_sahne_{sid}.json"
                if p.exists():
                    sahneler[sid] = json.loads(p.read_text(encoding="utf-8"))

        if 2 in args.adim:
            m = tur_sapta.prompt_olustur(plan, sahneler)
            cevap, bilgi = sor_json(m["system"], m["user"], args.saglayici)
            _yaz("kimi_tur.json", cevap)
            hatalar, uyarilar = tur_sapta.dogrula_tur(cevap, plan)
            _rapor("tür saptama", hatalar, uyarilar, bilgi)
            if not hatalar:
                ayarlar = tur_sapta.ayarlari_uret(cevap, plan, tur_sapta.profilleri_yukle())
                _yaz("kimi_tur_ayarlari.json", ayarlar)
                for s in ayarlar["sahneler"]:
                    print(f"   {s['sahne_id']}: {s['baskin_tur']} | "
                          + ", ".join(f"{t} %{v * 100:.0f}" for t, v in s["tur_karisimi"].items())
                          + f" | güven {s['guven']}")

        if 3 in args.adim and "S04" in sahneler:
            tur = json.loads((KLASOR / "kimi_tur_ayarlari.json").read_text(encoding="utf-8")) \
                if (KLASOR / "kimi_tur_ayarlari.json").exists() else None
            m = shot_list.prompt_olustur(sahneler["S04"], tur)
            cevap, bilgi = sor_json(m["system"], m["user"], args.saglayici)
            _yaz("kimi_shot_S04.json", cevap)
            hatalar, uyarilar = shot_list.dogrula_shot(cevap, sahneler["S04"])
            _rapor("shot list S04", hatalar, uyarilar, bilgi)
    except Exception as e:
        print(f"\nDURDU: {type(e).__name__}: {e}", file=sys.stderr)
        _yaz("kimi_test_ozet.json", {"kayitlar": kayitlar, "durdu": str(e)})
        return 2

    _yaz("kimi_test_ozet.json", {"kayitlar": kayitlar})
    toplam = sum(k["sure_sn"] for k in kayitlar)
    print(f"\n{len(kayitlar)} çağrı, toplam {toplam:.0f} sn, "
          f"{sum(1 for k in kayitlar if k['hata'] == 0)} geçti / {sum(1 for k in kayitlar if k['hata'])} reddedildi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
