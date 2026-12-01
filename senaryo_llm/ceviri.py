"""Replikleri video modeli için İngilizceye çevirir (LTX, İngilizce tırnaklı repliği gerçek kelimelerle ve dudak
senkronuyla söyler: Zoraki hattı). Altyazı Türkçe kalır: dialogue.line / voiceover senaryodaki Türkçe metindir.
Çeviri yalnızca video prompt'una girer ve <klasor>/replik_en.json'da önbelleklenir."""
from __future__ import annotations

import json
from pathlib import Path

SISTEM = ("You translate short spoken lines from a Turkish period story (early-1900s Ottoman village, children and "
          "stablemen) into natural, concise spoken English for a video model's dialogue. Keep meaning, tone and length "
          "(a line must be speakable in the same time), no stage directions, no quotes inside the text. "
          "Return a single JSON object: {\\"ceviriler\\": [{\\"tr\\": <original>, \\"en\\": <English>}]} with one entry "
          "per input line, in the same order.")


def satirlar(bolum: dict) -> list[str]:
    cikis: list[str] = []
    for s in bolum["shots"]:
        for m in ((s.get("dialogue") or {}).get("line"), s.get("voiceover")):
            if m and m.strip() and m.strip() not in cikis:
                cikis.append(m.strip())
    return cikis


def uret(bolum: dict, yol: Path, saglayici: str = "deepseek") -> dict[str, str]:
    """{türkçe: ingilizce}. Önbellekte olmayan satırlar tek LLM çağrısıyla çevrilir."""
    onbellek: dict[str, str] = json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else {}
    eksik = [m for m in satirlar(bolum) if m not in onbellek]
    if eksik:
        from llm import sor_json

        cevap, _ = sor_json(SISTEM, json.dumps({"lines": eksik}, ensure_ascii=False), saglayici)
        for c in cevap.get("ceviriler", []):
            if c.get("tr") in eksik and (c.get("en") or "").strip():
                onbellek[c["tr"]] = c["en"].strip().replace('"', "'")
        yol.write_text(json.dumps(onbellek, ensure_ascii=False, indent=2), encoding="utf-8")
    return onbellek
