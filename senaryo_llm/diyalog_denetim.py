"""Replik denetimi (salt okunur): her replik doğru konuşana verilmiş mi, konuşan o planda kadrajda mı, prompt'a doğru adla girmiş mi.

Murat (2026-12-01): "diyalogları doğru aktörlere verdiğinden emin misin ve diyalogu olan aktörlerin çekimde olmasına dikkat et".
Kontroller (bolum_shots.json + bolum klasöründeki sahne_SXX.json + bible + multishot prompt'ları):
  1. Plandaki replik, kaynak satırlardaki bir diyalogla birebir aynı metin VE aynı karakter_id mi?
  2. Konuşan, planın `characters` listesinde (kadrajda) mı? Ekranda konuşan biri kadrajda değilse HATA.
  3. Senaryodaki 'ekranda' her replik bir planda var mı (atlanan/yinelenen replik)?
  4. Multishot prompt'unda replik, konuşanın adıyla ("<ad> says in English ...") mı geçiyor ve o ad aynı plandaki kişi mi?
Çıktı: bulgu listesi; hiç bulgu yoksa 0 döner.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def denetle(bolum: dict, sahneler: dict[str, dict], bible: dict, ceviri: dict[str, str] | None = None) -> list[str]:
    import multishot

    bulgu: list[str] = []
    kar = {c["id"]: c for c in bible.get("characters", [])}
    kullanilan: dict[tuple[str, int], int] = {}
    for sh in bolum["shots"]:
        no = f"{sh.get('scene')}#{sh['shot']}"
        sahne = sahneler.get(sh.get("scene"), {})
        satir = {s["satir_no"]: s for s in sahne.get("satirlar", [])}
        d = sh.get("dialogue")
        if not d or not (d.get("line") or "").strip():
            continue
        es = [n for n in sh.get("kaynak_satirlar", []) if satir.get(n, {}).get("tip") == "diyalog"
              and satir[n].get("replik", "").strip() == d["line"].strip()]
        if not es:
            bulgu.append(f"{no}: replik kaynak satırlardaki hiçbir diyalogla eşleşmiyor: \"{d['line'][:50]}\"")
        for n in es:
            kullanilan[(sh["scene"], n)] = kullanilan.get((sh["scene"], n), 0) + 1
            gercek = satir[n].get("karakter_id")
            if gercek != d.get("speaker"):
                bulgu.append(f"{no}: replik {n}. satırda '{gercek}' tarafından söyleniyor ama planda konuşan '{d.get('speaker')}'")
            if satir[n].get("ses_kaynagi", "ekranda") == "ekranda" and gercek not in sh.get("characters", []):
                bulgu.append(f"{no}: ekranda konuşan '{gercek}' bu planın kadrajında yok")
        if d.get("speaker") not in kar:
            bulgu.append(f"{no}: konuşan '{d.get('speaker')}' bible'da yok")
    for sid, sahne in sahneler.items():
        for s in sahne.get("satirlar", []):
            if s.get("tip") == "diyalog" and s.get("ses_kaynagi", "ekranda") == "ekranda":
                if kullanilan.get((sid, s["satir_no"]), 0) == 0:
                    bulgu.append(f"{sid}: {s['satir_no']}. satırdaki replik hiçbir planda yok ({s['karakter_id']}: \"{s['replik'][:40]}\")")
                elif kullanilan[(sid, s["satir_no"])] > 1:
                    bulgu.append(f"{sid}: {s['satir_no']}. satırdaki replik {kullanilan[(sid, s['satir_no'])]} planda tekrar ediyor")
    # prompt düzeyi: replik doğru kişiye atfedilmiş mi
    for g in multishot.olustur(bolum, bible, None, ceviri):
        for sh in bolum["shots"]:
            if sh["shot"] not in g["shots"] or sh.get("scene") != g["scene"]:
                continue
            d = sh.get("dialogue")
            if not d or not (ceviri or {}).get((d.get("line") or "").strip()):
                continue
            en = ceviri[d["line"].strip()]
            if en not in g["prompt"]:
                bulgu.append(f"grup {g['grup']}: shot {sh['shot']} repliği prompt'ta yok")
                continue
            onc = g["prompt"].split(en)[0][-80:]
            ad = multishot._ad(kar[d["speaker"]]) if d["speaker"] in kar else d["speaker"]
            if sh.get("lip_sync") and f"{ad} says" not in onc:
                bulgu.append(f"grup {g['grup']}: shot {sh['shot']} repliği '{ad}' adına atfedilmemiş: ...{onc[-50:]}")
    return bulgu


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Replik/konuşan/kadraj denetimi (salt okunur)")
    ap.add_argument("klasor", type=Path, help="bölüm klasörü (bolum_shots.json, sahne_SXX.json, replik_en.json içeren)")
    ap.add_argument("--bible", type=Path, required=True)
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    bolum = oku(a.klasor / "bolum_shots.json")
    sahneler = {p.stem.removeprefix("sahne_"): oku(p) for p in sorted(a.klasor.glob("sahne_S*.json"))}
    en = a.klasor / "replik_en.json"
    bulgu = denetle(bolum, sahneler, oku(a.bible), oku(en) if en.exists() else None)
    for b in bulgu:
        print("BULGU", b)
    print(f"{len(bulgu)} bulgu")
    return 1 if bulgu else 0


if __name__ == "__main__":
    raise SystemExit(main())
