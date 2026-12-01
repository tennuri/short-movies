"""Sahne düzeni (staging): her sahne için sabit, İngilizce, tek paragraflık yerleşim tarifi.

Sorun (Kaşağı v3, Murat 2026-12-01): grupların her biri ayrı bir T2V üretimi; konuşma sürerken karakterler bir
çekimden ötekine farklı mesafelerde ve yerlerde duruyor, nesneler yer değiştiriyor. Çözüm: sahne başına bir kez
"kim nerede, aralarında kaç adım, nesneler nerede, kamera hangi taraftan" yazılır ve sahnenin HER grubunun prompt'una
aynen konur. Çeviri/önbellek: <klasor>/sahne_duzeni.json.
"""
from __future__ import annotations

import json
from pathlib import Path

SISTEM = (
    "You are a film blocking supervisor. For ONE scene, write a single compact English paragraph (max 55 words) that "
    "fixes the physical layout so every video shot of the scene keeps it consistent: where each character stands or "
    "sits relative to the set (door, wall, window, stall), the distance between the characters in steps or metres and "
    "how they face each other, where the key props are (and who holds them), and which side of the frame each "
    "character stays on (keep the 180-degree line). Use only characters, props and places that appear in the scene. "
    "Present tense, concrete, no camera moves, no emotions. Write ONLY in English: refer to people by their given "
    "English label (a non-English name such as the narrator becomes 'the boy' or 'the child', 'Babam' becomes 'the "
    "father') and translate every prop and place into English (kaşağı = curry comb). Return a single JSON object: {\"duzen\": \"<paragraph>\"}.")


def sahne_metni(sahne: dict, karakterler: dict[str, str]) -> str:
    satir = []
    for s in sahne["satirlar"]:
        if s["tip"] == "aksiyon":
            satir.append(f"- (action) {s['metin']}")
        elif s["tip"] == "diyalog":
            satir.append(f"- {karakterler.get(s['karakter_id'], s['karakter_id'])}: \"{s['replik']}\"")
    return "\n".join(satir)


def uret(sahneler: dict[str, dict], bible: dict, yol: Path, saglayici: str = "deepseek") -> dict[str, str]:
    onbellek: dict[str, str] = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else {}
    from llm import sor_json

    ad = {c["id"]: (c["name"] if c["name"].isascii() else "the boy/child narrator") for c in bible.get("characters", [])}
    mekan = {m["id"]: m.get("visual", "") for m in bible.get("locations", [])}
    for sid, sahne in sahneler.items():
        if sid in onbellek:
            continue
        m = mekan.get(sahne["baslik_satiri"]["mekan_id"], "")
        kullanici = (f"Scene {sid}. Location: {m}\n"
                     f"Characters: {', '.join(ad.get(k, k) for k in sorted({s['karakter_id'] for s in sahne['satirlar'] if s['tip'] == 'diyalog'} | {k for s in sahne['satirlar'] if s['tip'] == 'aksiyon' for k in s.get('karakter_idler', [])}))}\n"
                     f"Script lines (Turkish dialogue is for context only):\n{sahne_metni(sahne, ad)}")
        cevap, _ = sor_json(SISTEM, kullanici, saglayici)
        duzen = (cevap.get("duzen") or "").strip().replace('"', "'")
        for tr, en in (("kaşağı", "curry comb"), ("Kaşağı", "Curry comb"), ("Anlatıcı", "the boy"), ("Babam", "the father")):
            duzen = duzen.replace(tr, en)
        if duzen:
            onbellek[sid] = duzen
            yol.write_text(json.dumps(onbellek, ensure_ascii=False, indent=2), encoding="utf-8")
    return onbellek


GRUP_SISTEM = (
    "You are a film blocking supervisor. Describe ONLY the physical layout at the START of the given group of shots "
    "(single English paragraph, max 45 words): where each character stands, sits or rides relative to the set, the "
    "distance between characters in steps or metres and how they face each other, where key props are and WHO HOLDS "
    "THEM, and which side of the frame each character stays on (keep the 180-degree line). Positions and props "
    "change during a scene (a child is lifted onto a horse, a tool changes hands): track the earlier script lines in "
    "order to know the state when this group begins. The group's own events are given for context only: NEVER "
    "describe, mention or hint at what happens during the group (no 'then', 'later', 'jumps', 'lifts'); only the "
    "starting state. If the group's own events show someone already in a position (e.g. already on the horse), use "
    "that as the starting state only when earlier lines do not contradict it. Use only characters, props and "
    "places in the script lines. Present tense, concrete, no camera moves, no emotions. English only (non-English "
    "names: the narrator = 'the boy'). Return JSON {\"duzen\": \"<paragraph>\"}.")


def uret_gruplar(bolum: dict, sahneler: dict[str, dict], bible: dict, yol: Path, saglayici: str = "deepseek") -> dict[str, str]:
    """Her grup için ('S01#13' anahtarlı, grubun ilk planı) sahne düzeni; sahne geneli kayıt da aynı dosyada kalır.
    Önbellek: yol. Kaşağı v3 (2026-12-01): sahne boyu tek düzen, çocuk ata bindikten sonra da 'kaşağı Dadaruh'ta' diyordu."""
    import multishot
    from llm import sor_json

    onbellek: dict[str, str] = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else {}
    ad = {c["id"]: (c["name"] if c["name"].isascii() else "the boy (narrator)") for c in bible.get("characters", [])}
    mekan = {m["id"]: m.get("visual", "") for m in bible.get("locations", [])}
    onceki: dict[str, str] = {}
    for g in multishot.gruplar(bolum["shots"]):
        sid = g[0].get("scene")
        sahne = sahneler.get(sid)
        anahtar = f"{sid}#{g[0]['shot']}"
        if not sahne:
            continue
        if anahtar not in onbellek:
            ilk = g[0]["shot"]
            satirlar = {x["satir_no"]: x for x in sahne["satirlar"]}
            grup_satir = [n for sh in g for n in sh.get("kaynak_satirlar", [])]
            gecmis: list[int] = []
            for sh in bolum["shots"]:
                if sh.get("scene") == sid and sh["shot"] < ilk:
                    gecmis += [n for n in sh.get("kaynak_satirlar", []) if n not in gecmis and n not in grup_satir]

            def satir_metni(nolar: list[int]) -> str:
                m = []
                for n in sorted(set(nolar)):
                    x = satirlar.get(n, {})
                    if x.get("tip") == "aksiyon":
                        m.append(f"- (action) {x['metin']}")
                    elif x.get("tip") == "diyalog":
                        m.append(f"- {ad.get(x['karakter_id'], x['karakter_id'])}: \"{x['replik']}\"")
                return "\n".join(m)

            kullanici = (f"Scene {sid}. Location: {mekan.get(sahne['baslik_satiri']['mekan_id'], '')}\n"
                         f"Characters: {', '.join(ad.get(k, k) for k in sorted({c for sh in g for c in sh['characters']}))}\n"
                         f"EARLIER script lines (state tracking):\n{satir_metni(gecmis) or '- (scene start)'}\n"
                         f"THIS GROUP's events (context only, do not describe):\n{satir_metni(grup_satir)}"
                         + (f"\nPrevious group's starting layout: {onceki[sid]}" if sid in onceki else ""))
            cevap, _ = sor_json(GRUP_SISTEM, kullanici, saglayici)
            duzen = (cevap.get("duzen") or "").strip().replace('"', "'")
            for tr, en in (("kaşağı", "curry comb"), ("Kaşağı", "Curry comb"), ("Anlatıcı", "the boy"), ("Babam", "the father")):
                duzen = duzen.replace(tr, en)
            if duzen:
                onbellek[anahtar] = duzen
                yol.write_text(json.dumps(onbellek, ensure_ascii=False, indent=2), encoding="utf-8")
        if anahtar in onbellek:
            onceki[sid] = onbellek[anahtar]
    return onbellek
