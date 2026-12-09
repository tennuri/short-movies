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
            if en not in g["prompt"] and en.rstrip(".") not in g["prompt"]:
                bulgu.append(f"grup {g['grup']}: shot {sh['shot']} repliği prompt'ta yok")
                continue
            onc = g["prompt"].split(en)[0][-80:]
            ad = multishot._ad(kar[d["speaker"]]) if d["speaker"] in kar else d["speaker"]
            if sh.get("lip_sync") and f"{ad} says" not in onc:
                bulgu.append(f"grup {g['grup']}: shot {sh['shot']} repliği '{ad}' adına atfedilmemiş: ...{onc[-50:]}")
    return bulgu


def duzelt(bolum: dict, sahneler: dict[str, dict], konusan: dict[tuple[str, int], str]) -> list[str]:
    """Konuşan düzeltmesi + ekranda konuşanın kadraja eklenmesi ve lip_sync'in açılması. bolum ve sahneler yerinde
    değişir. konusan: (sahne_id, satir_no) -> doğru karakter_id."""
    yapilan: list[str] = []
    for (sid, no), kim in konusan.items():
        for x in sahneler.get(sid, {}).get("satirlar", []):
            if x["satir_no"] == no and x.get("karakter_id") != kim:
                yapilan.append(f"{sid} satır {no}: {x.get('karakter_id')} → {kim}")
                x["karakter_id"] = kim
    for sh in bolum["shots"]:
        sahne = sahneler.get(sh.get("scene"), {})
        satir = {x["satir_no"]: x for x in sahne.get("satirlar", [])}
        d = sh.get("dialogue")
        if not d:
            continue
        for n in sh.get("kaynak_satirlar", []):
            x = satir.get(n)
            if not x or x.get("tip") != "diyalog" or x.get("replik", "").strip() != (d.get("line") or "").strip():
                continue
            no = f"{sh['scene']}#{sh['shot']}"
            if d.get("speaker") != x["karakter_id"]:
                yapilan.append(f"{no}: konuşan {d.get('speaker')} → {x['karakter_id']}")
                d["speaker"] = x["karakter_id"]
            if x.get("ses_kaynagi", "ekranda") == "ekranda":
                if x["karakter_id"] not in sh["characters"]:
                    sh["characters"].append(x["karakter_id"])
                    yapilan.append(f"{no}: konuşan {x['karakter_id']} kadraja eklendi")
                if not sh.get("lip_sync"):
                    sh["lip_sync"] = True
                    yapilan.append(f"{no}: lip_sync açıldı")
    return yapilan


EYLEM_SISTEM = (
    "You rewrite ONE shot's action line for an AI video prompt. English, present tense, concrete, max 45 words, no "
    "camera terms, no quotation marks, never write the spoken line itself. The speaker named in the input is the one "
    "who performs the spoken line in this shot (show them speaking / reacting as the line implies); the listener "
    "reacts. Use only the listed characters and the facts in the script lines, in the script's order. Keep the shot "
    "size/angle in mind (what is visible). Return JSON: {\"action\": \"...\"}.")


def eylem_yeniden(bolum: dict, sahneler: dict[str, dict], bible: dict, hedefler: list[tuple[str, int]],
                  saglayici: str = "deepseek") -> list[str]:
    """Konuşanı değişen planların action alanını, kaynak satırlara ve doğru konuşana göre LLM ile yeniden yazar."""
    from llm import sor_json

    ad = {c["id"]: c["name"] if c["name"].isascii() else "the boy (narrator)" for c in bible.get("characters", [])}
    yapilan = []
    for sh in bolum["shots"]:
        if (sh.get("scene"), sh["shot"]) not in hedefler:
            continue
        satir = {x["satir_no"]: x for x in sahneler.get(sh["scene"], {}).get("satirlar", [])}
        metin = []
        for n in sh.get("kaynak_satirlar", []):
            x = satir.get(n, {})
            if x.get("tip") == "diyalog":
                metin.append(f"- {ad.get(x['karakter_id'], x['karakter_id'])} says: \"{x['replik']}\"")
            elif x.get("tip") == "aksiyon":
                metin.append(f"- (action) {x['metin']}")
        d = sh.get("dialogue") or {}
        oncekiler = [x for x in bolum["shots"] if x.get("scene") == sh["scene"] and x["shot"] < sh["shot"]][-3:]
        gecmis = "".join(f"\n- shot {x['shot']}: {x['action']}" for x in oncekiler)
        kullanici = (f"Earlier shots of this scene (who is where, who holds which prop, carry that state forward):{gecmis}\n"
                     f"Shot {sh['shot']} ({sh['size']} at {sh['angle']}, {sh['movement']}). Characters in frame: "
                     f"{', '.join(ad.get(k, k) for k in sh['characters'])}. Speaker: {ad.get(d.get('speaker'), d.get('speaker'))}.\n"
                     f"Script lines:\n" + "\n".join(metin) + f"\nOld action (may name the wrong speaker): {sh['action']}")
        cevap, _ = sor_json(EYLEM_SISTEM, kullanici, saglayici)
        yeni = (cevap.get("action") or "").strip().replace('"', "'")
        if yeni:
            yapilan.append(f"{sh['scene']}#{sh['shot']}: {sh['action']!r} → {yeni!r}")
            sh["action"] = yeni
    return yapilan


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Replik/konuşan/kadraj denetimi (salt okunur)")
    ap.add_argument("klasor", type=Path, help="bölüm klasörü (bolum_shots.json, sahne_SXX.json, replik_en.json içeren)")
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--duzelt", action="store_true", help="düzeltmeleri bolum_shots.json, shots_SXX.json ve sahne_SXX.json'a yaz")
    ap.add_argument("--konusan", action="append", default=[], metavar="S01:15=karakter_id",
                    help="senaryodaki satırın doğru konuşanı (birden çok kez verilebilir)")
    ap.add_argument("--eylem", action="append", default=[], metavar="S01#14",
                    help="bu planın action alanını LLM ile yeniden yaz (--duzelt ile birlikte; DEEPSEEK anahtarı gerekir)")
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    bolum = oku(a.klasor / "bolum_shots.json")
    sahneler = {p.stem.removeprefix("sahne_"): oku(p) for p in sorted(a.klasor.glob("sahne_S*.json"))}
    if a.duzelt:
        konusan = {}
        for k in a.konusan:
            yer, kim = k.split("=")
            sid, no = yer.split(":")
            konusan[(sid, int(no))] = kim
        yapilan = duzelt(bolum, sahneler, konusan)
        hedef = [(x.split("#")[0], int(x.split("#")[1])) for x in a.eylem]
        if hedef:
            yapilan += ["EYLEM " + y for y in eylem_yeniden(bolum, sahneler, oku(a.bible), hedef)]
        for y in yapilan:
            print("DUZELTILDI", y)
        for sid, sahne in sahneler.items():
            (a.klasor / f"sahne_{sid}.json").write_text(json.dumps(sahne, ensure_ascii=False, indent=2), encoding="utf-8")
        (a.klasor / "bolum_shots.json").write_text(json.dumps(bolum, ensure_ascii=False, indent=2), encoding="utf-8")
        for p in sorted(a.klasor.glob("shots_S*.json")):  # sahne bazlı dosyalar asıl kaynaktır; birleştirme onları okur
            blok = oku(p)
            kim = {sh["shot"]: sh for sh in bolum["shots"] if sh.get("scene") == p.stem.removeprefix("shots_")}
            for sh in blok.get("shots", []):
                if sh["shot"] in kim:
                    sh.update({k: kim[sh["shot"]][k] for k in ("dialogue", "characters", "lip_sync", "action") if k in kim[sh["shot"]]})
            p.write_text(json.dumps(blok, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{len(yapilan)} düzeltme yazıldı")
    en = a.klasor / "replik_en.json"
    bulgu = denetle(bolum, sahneler, oku(a.bible), oku(en) if en.exists() else None)
    for b in bulgu:
        print("BULGU", b)
    print(f"{len(bulgu)} bulgu")
    return 1 if bulgu else 0


if __name__ == "__main__":
    raise SystemExit(main())
