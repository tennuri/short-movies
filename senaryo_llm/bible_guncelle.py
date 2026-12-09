"""Bölüm planındaki bible_degisiklikleri'ni insan onaylı öneriye çevirir ve onaylanınca bible'a yazar.

Akış (watcher.py içinden):
  1. Plan yazılınca `oneri_hazirla` her değişiklik için bir bible yaması hazırlar:
       yeni_karakter / yeni_mekan  -> "ekle": LLM'in yazdığı taslak kayıt (visual İngilizce; karakterde ses_profili)
       olum                        -> "guncelle": karakter durum "olu", olum_bolumu N
       durum/ilişki/sır            -> yama yok; yalnızca degisiklik_gecmisi'ne kayıt
     Öneri <proje>/bNN/bible_oneri.json (+ .md) olarak yazılır, aşama insan_bekliyor olur.
  2. İnsan dosyayı inceler; gerekirse yamaları elle düzeltir (ör. taslak visual) ya da değişiklik siler.
  3. `watcher.py onay <proje> bible --bolum N` -> `uygula`: yamalar uygulanır, degisiklik_gecmisi'ne yazılır,
     sonuç bible şemasına ve doğrulayıcıya karşı kontrol edilir; geçmezse bible'a dokunulmaz.

Kullanım (elle):
    python bible_guncelle.py oneri bible.json b02/plan.json --cikti b02/bible_oneri.json [--llm-yok]
    python bible_guncelle.py uygula bible.json b02/bible_oneri.json
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

YENI = {"yeni_karakter": ("characters", "karakter_"), "yeni_mekan": ("locations", "mekan_")}

TASLAK_SISTEM = """You extend a TV series bible with ONE new entry. Return only JSON, no prose.
For a character return: {"id", "name", "role", "yas" (integer, optional), "visual", "ses_profili"}.
ses_profili: {"konusma_tarzi", "resmiyet", "cumle_uzunlugu", "sik_kullandigi": [], "asla_soylemez": [],
"ornek_replikler": [at least one]} - these speech fields are written in TURKISH.
For a location return: {"id", "name", "visual"}.
"visual" is ENGLISH only (it goes to an image/video model): at least two concrete sentences, distinctive and
consistent with the series style and era; for a character give age, build, face, hair, wardrobe and colors.
"name" keeps the Turkish name used in the series. Use exactly the given id. Never use Turkish letters in visual."""


def simdi() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _kayit(bible: dict, alan: str, kimlik: str | None) -> dict | None:
    return next((x for x in bible.get(alan, []) if x.get("id") == kimlik), None)


def _baglam(plan: dict, d: dict) -> dict:
    """Taslak için plandaki ipuçları: adı, rolü, geçtiği sahnelerin özetleri."""
    hid = d.get("hedef_id")
    plan_kaydi = next((m for m in plan.get("mekanlar", []) if m.get("mekan_id") == hid), None) or \
        next((k for k in plan.get("karakterler", []) if k.get("karakter_id") == hid), None)
    sahneler = [s.get("ozet", "") for s in plan.get("sahneler", [])
                if s.get("mekan_id") == hid or hid in s.get("karakter_idler", [])]
    return {"plan_kaydi": plan_kaydi, "sahne_ozetleri": sahneler[:6]}


def taslak_mesaji(bible: dict, plan: dict, d: dict, hatalar: list[str] | None = None) -> str:
    alan = YENI[d["tur"]][0]
    ornek = [{k: v for k, v in x.items() if k != "ses_profili" or alan == "characters"}
             for x in bible.get(alan, [])[:2]]
    satirlar = [f"Series: {bible.get('title')} | style: {bible.get('style')}", f"Tone: {bible.get('ton', '')}",
                f"Existing {alan} (format example): {json.dumps(ornek, ensure_ascii=False)}",
                f"New entry type: {'character' if alan == 'characters' else 'location'}; id: {d['hedef_id']}",
                f"Episode {plan.get('bolum_no')} change note (Turkish): {d.get('aciklama', '')}",
                f"Episode context: {json.dumps(_baglam(plan, d), ensure_ascii=False)}"]
    if hatalar:
        satirlar += ["Your previous entry failed validation, fix:", *[f"- {h}" for h in hatalar]]
    return "\n".join(satirlar)


def _taslak_hatalari(bible: dict, alan: str, taslak: dict) -> list[str]:
    from kitap_bible import dogrula_bible

    deneme = copy.deepcopy(bible)
    deneme[alan] = [x for x in deneme.get(alan, []) if x.get("id") != taslak.get("id")] + [taslak]
    hatalar, uyarilar = dogrula_bible(deneme)
    kimlik = str(taslak.get("id"))
    return [h for h in hatalar if alan in h or kimlik in h] + [u for u in uyarilar if u.startswith(kimlik)]


def taslak_uret(bible: dict, plan: dict, d: dict, sor_json) -> tuple[dict | None, list[str]]:
    """LLM ile yeni kayıt taslağı; bir düzeltme turu. (taslak, kalan sorunlar) döner."""
    alan = YENI[d["tur"]][0]
    hatalar: list[str] | None = None
    taslak = None
    for _ in range(2):
        taslak, _bilgi = sor_json(TASLAK_SISTEM, taslak_mesaji(bible, plan, d, hatalar))
        taslak["id"] = d["hedef_id"]
        hatalar = _taslak_hatalari(bible, alan, taslak)
        if not hatalar:
            break
    return taslak, hatalar or []


def oneri_hazirla(plan: dict, bible: dict, sor_json=None) -> dict:
    """sor_json(system, user) -> (dict, bilgi). None ise yeni kayıt taslağı boş kalır (insan doldurur)."""
    n = plan["bolum_no"]
    kullanilan = {s.get("mekan_id") for s in plan.get("sahneler", [])} | \
        {k for s in plan.get("sahneler", []) for k in s.get("karakter_idler", [])}
    oneriler = []
    for d in plan.get("bible_degisiklikleri", []):
        o = {"tur": d["tur"], "hedef_id": d.get("hedef_id"), "aciklama": d.get("aciklama", ""), "yama": [],
             "sorunlar": []}
        hid = d.get("hedef_id")
        if d["tur"] in YENI:
            alan, onek = YENI[d["tur"]]
            if not hid or not hid.startswith(onek):
                o["sorunlar"].append(f"hedef_id '{hid}' '{onek}...' biçiminde olmalı; yama elle yazılmalı")
            elif _kayit(bible, alan, hid):
                o["sorunlar"].append(f"{hid} bible'da zaten var; yalnızca geçmişe yazılır")
            else:
                taslak, sorun = None, ["taslak yok: LLM kullanılmadı, kaydı elle doldurun"]
                if sor_json:
                    try:
                        taslak, sorun = taslak_uret(bible, plan, d, sor_json)
                    except Exception as e:  # taslak olmadan da öneri insana gider
                        sorun = [f"taslak üretilemedi: {type(e).__name__}: {e}"]
                o["yama"].append({"islem": "ekle", "alan": alan, "kayit": taslak or {"id": hid}})
                o["sorunlar"] += sorun
                o["engelleyici"] = hid in kullanilan  # bu bölümün kare/video aşaması visual'a muhtaç
        elif d["tur"] == "olum":
            if _kayit(bible, "characters", hid):
                o["yama"].append({"islem": "guncelle", "alan": "characters", "id": hid,
                                  "alanlar": {"durum": "olu", "olum_bolumu": n}})
            else:
                o["sorunlar"].append(f"ölen karakter '{hid}' bible'da yok; yalnızca geçmişe yazılır")
        oneriler.append(o)
    return {"bolum_no": n, "olusturma": simdi(), "durum": "onay_bekliyor",
            "engelleyici": any(o.get("engelleyici") for o in oneriler), "degisiklikler": oneriler}


def uygula(bible: dict, oneri: dict, onay_notu: str = "") -> tuple[dict, list[str], list[str]]:
    """Onaylanan öneriyi bible kopyasına uygular. (yeni_bible, hatalar, uyarilar); hata varsa bible'ı yazmayın.
    Aynı bölümün aynı değişikliği ikinci kez yazılmaz (idempotent)."""
    from kitap_bible import dogrula_bible

    yeni = copy.deepcopy(bible)
    gecmis = yeni.setdefault("degisiklik_gecmisi", [])
    n = oneri["bolum_no"]
    hatalar: list[str] = []
    for o in oneri["degisiklikler"]:
        anahtar = (n, o["tur"], o.get("hedef_id"), o.get("aciklama", ""))
        if any((g["bolum_no"], g["tur"], g.get("hedef_id"), g["aciklama"]) == anahtar for g in gecmis):
            continue
        for y in o.get("yama", []):
            alan = y.get("alan")
            if alan not in ("characters", "locations"):
                hatalar.append(f"{o['tur']} {o.get('hedef_id')}: bilinmeyen alan '{alan}'")
                continue
            if y["islem"] == "ekle":
                kayit = y.get("kayit") or {}
                if _kayit(yeni, alan, kayit.get("id")):
                    hatalar.append(f"{kayit.get('id')} zaten var; 'ekle' yerine 'guncelle' kullanın")
                else:
                    yeni[alan].append(kayit)
            elif y["islem"] == "guncelle":
                hedef = _kayit(yeni, alan, y.get("id"))
                if hedef is None:
                    hatalar.append(f"güncellenecek '{y.get('id')}' {alan} içinde yok")
                else:
                    hedef.update(y.get("alanlar", {}))
            else:
                hatalar.append(f"bilinmeyen yama işlemi '{y['islem']}'")
        g = {"bolum_no": n, "tur": o["tur"], "aciklama": o.get("aciklama", ""), "onay_zamani": simdi()}
        if o.get("hedef_id"):
            g["hedef_id"] = o["hedef_id"]
        if onay_notu:
            g["onay_notu"] = onay_notu
        gecmis.append(g)
    h, uyarilar = dogrula_bible(yeni)
    return yeni, hatalar + h, uyarilar


def md(oneri: dict, komut: str = "") -> str:
    s = [f"# Bölüm {oneri['bolum_no']} bible değişiklik önerisi", "",
         f"Durum: {oneri['durum']}" + (" — bu bölümün kare/video aşaması onayı bekliyor" if oneri.get("engelleyici") else ""),
         "", "Yamaları düzeltmek ya da bir değişikliği çıkarmak için `bible_oneri.json`'u düzenleyin.", ""]
    for i, o in enumerate(oneri["degisiklikler"], 1):
        s.append(f"## {i}. {o['tur']} — {o.get('hedef_id') or '(hedef yok)'}")
        s += ["", o.get("aciklama", ""), ""]
        for y in o.get("yama", []):
            s += [f"- {y['islem']} {y['alan']}:", "", "```json",
                  json.dumps(y.get("kayit") or {"id": y.get("id"), **y.get("alanlar", {})}, ensure_ascii=False, indent=1),
                  "```"]
        if not o.get("yama"):
            s.append("- Bible kaydı değişmez; degisiklik_gecmisi'ne yazılır.")
        s += [f"- SORUN: {x}" for x in o.get("sorunlar", [])]
        s.append("")
    if komut:
        s += ["Onay: `" + komut + "`", "Ret: `" + komut + " --reddet`"]
    return "\n".join(s) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="bible_degisiklikleri -> onaylı bible güncellemesi")
    alt = ap.add_subparsers(dest="komut", required=True)
    p = alt.add_parser("oneri")
    p.add_argument("bible", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--cikti", type=Path, required=True)
    p.add_argument("--saglayici", default="deepseek")
    p.add_argument("--llm-yok", action="store_true")
    p = alt.add_parser("uygula")
    p.add_argument("bible", type=Path)
    p.add_argument("oneri", type=Path)
    p.add_argument("--not", dest="not_", default="")
    a = ap.parse_args(argv)
    bible = json.loads(a.bible.read_text(encoding="utf-8"))
    if a.komut == "oneri":
        sor = None
        if not a.llm_yok:
            from llm import sor_json
            sor = lambda s, u: sor_json(s, u, a.saglayici)  # noqa: E731
        o = oneri_hazirla(json.loads(a.plan.read_text(encoding="utf-8")), bible, sor)
        a.cikti.write_text(json.dumps(o, ensure_ascii=False, indent=2), encoding="utf-8")
        a.cikti.with_suffix(".md").write_text(md(o), encoding="utf-8")
        print(f"-> {a.cikti}: {len(o['degisiklikler'])} değişiklik")
        return 0
    yeni, hatalar, uyarilar = uygula(bible, json.loads(a.oneri.read_text(encoding="utf-8")), a.not_)
    for u in uyarilar:
        print(f"UYARI  {u}")
    if hatalar:
        for h in hatalar:
            print(f"HATA   {h}")
        return 1
    a.bible.write_text(json.dumps(yeni, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {a.bible} güncellendi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
