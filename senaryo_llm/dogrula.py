"""Senaryo LLM bölüm planı doğrulayıcı.

JSON Schema'nın yakalayamadığı çapraz kimlik ve mantık kontrollerini yapar.

Kullanım:
    python dogrula.py plan.json
    python dogrula.py plan.json --kadro kadro.json --sure-toleransi 0.2

kadro.json: daha önce tanıtılmış karakter kimliklerinin listesi, ör. ["karakter_elif"].

Pipeline içinden:
    from dogrula import dogrula
    hatalar, uyarilar = dogrula(plan_dict)

Hata = plan reddedilir (Senaryo LLM yeniden üretir). Uyarı = log'a düşer, plan geçer.
Çıkış kodu: 0 geçti, 1 hata var, 2 dosya okunamadı.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import jsonschema

SEMA_YOLU = Path(__file__).with_name("bolum_plani.schema.json")


SAHNE_SURE = (20, 120)  # kısa format: sahne başı sn (içeriğe göre)
SURE_SINIRI = True  # proje "hedef_sure": 0 ise watcher kapatır (sahne/bölüm süresi serbest)

def _sema() -> dict:
    return json.loads(SEMA_YOLU.read_text(encoding="utf-8"))


def dogrula(
    plan: dict,
    kadro: set[str] | None = None,
    sure_toleransi: float = 0.2,
) -> tuple[list[str], list[str]]:
    hatalar: list[str] = []
    uyarilar: list[str] = []

    # 1) Şema
    validator = jsonschema.Draft202012Validator(_sema())
    sema_hatalari = sorted(validator.iter_errors(plan), key=lambda e: list(map(str, e.path)))
    for e in sema_hatalari:
        yol = "/".join(str(p) for p in e.path) or "(kök)"
        hatalar.append(f"şema: {yol}: {e.message}")
    if sema_hatalari:
        # Yapı bozuksa çapraz kontroller anlamsız sonuç verir.
        return hatalar, uyarilar

    sahneler = plan["sahneler"]
    sahne_idler = [s["sahne_id"] for s in sahneler]
    karakterler = {k["karakter_id"] for k in plan["karakterler"]}
    mekanlar = {m["mekan_id"] for m in plan["mekanlar"]}
    cizgiler = {c["cizgi_id"] for c in plan["hikaye_cizgileri"]}

    # 2) Tekillik
    for adi, liste in (
        ("sahne_id", sahne_idler),
        ("karakter_id", [k["karakter_id"] for k in plan["karakterler"]]),
        ("mekan_id", [m["mekan_id"] for m in plan["mekanlar"]]),
        ("cizgi_id", [c["cizgi_id"] for c in plan["hikaye_cizgileri"]]),
    ):
        tekrar = sorted({x for x in liste if liste.count(x) > 1})
        if tekrar:
            hatalar.append(f"tekrarlanan {adi}: {', '.join(tekrar)}")

    # 2b) Olay örgüsü: sahneler birbirinden bağımsız anlatılmaz (Murat: "sahneler birbirinden çok bağımsız")
    if len(sahneler) > 1 and not (plan.get("olay_orgusu") or "").strip():
        hatalar.append("olay_orgusu eksik: bölümün olay zincirini ('A olur, bu yüzden B, bu yüzden C') tek paragrafta yaz")
    for i, s in enumerate(sahneler):
        if i > 0 and not (s.get("onceki_sahneden") or "").strip():
            hatalar.append(f"{s['sahne_id']}: onceki_sahneden boş; sahne önceki sahnenin hangi sonucundan doğuyor?")
        if i < len(sahneler) - 1 and not (s.get("sonraki_sahneye") or "").strip():
            hatalar.append(f"{s['sahne_id']}: sonraki_sahneye boş; bu sahnenin sonu sonrakini nasıl tetikliyor?")

    ana_disi = [x["sahne_id"] for x in sahneler if x.get("hikaye_cizgisi") != "A"]
    if len(sahneler) >= 2 and len(ana_disi) > len(sahneler) // 3:
        hatalar.append(f"sahnelerin çoğu ana çizgi (A) dışında: {', '.join(ana_disi)}; her sahne A'yı bir adım ilerletmeli, "
                       "B/C onun içine örülür (en çok sahnelerin üçte biri)")

    # 3) Hook / cliffhanger referansları
    for anahtar in ("hook", "cliffhanger"):
        sid = plan[anahtar]["sahne_id"]
        if sid not in sahne_idler:
            hatalar.append(f"{anahtar}.sahne_id '{sid}' sahneler içinde yok")
    if plan["hook"]["sahne_id"] in sahne_idler:
        sira = sahne_idler.index(plan["hook"]["sahne_id"])
        if sira > 1:
            uyarilar.append(f"hook {sira + 1}. sahnede; ilk iki sahnede olması beklenir")
    if plan["cliffhanger"]["sahne_id"] in sahne_idler and plan["cliffhanger"]["sahne_id"] != sahne_idler[-1]:
        uyarilar.append("cliffhanger son sahnede değil")

    # 4) Sahne içi referanslar
    sahnede_gorunen: set[str] = set()
    for s in sahneler:
        sid = s["sahne_id"]
        for kid in s["karakter_idler"]:
            sahnede_gorunen.add(kid)
            if kid not in karakterler:
                hatalar.append(f"{sid}: karakter '{kid}' karakterler listesinde yok")
        if s["mekan_id"] not in mekanlar:
            hatalar.append(f"{sid}: mekan '{s['mekan_id']}' mekanlar listesinde yok")
        if s["hikaye_cizgisi"] not in cizgiler:
            hatalar.append(f"{sid}: hikaye_cizgisi '{s['hikaye_cizgisi']}' tanımlı değil")
        if not s["karakter_idler"]:
            uyarilar.append(f"{sid}: sahnede hiç karakter yok")

    # 5) Kullanılmayan tanımlar
    for kid in sorted(karakterler - sahnede_gorunen):
        uyarilar.append(f"karakter '{kid}' hiçbir sahnede görünmüyor")
    for mid in sorted(mekanlar - {s["mekan_id"] for s in sahneler}):
        uyarilar.append(f"mekan '{mid}' hiçbir sahnede kullanılmıyor")
    for cid in sorted(cizgiler - {s["hikaye_cizgisi"] for s in sahneler}):
        uyarilar.append(f"hikâye çizgisi '{cid}' hiçbir sahnede ilerlemiyor")

    # 6) Süre
    if plan.get("format") == "short" and SURE_SINIRI:
        for s in sahneler:
            if not SAHNE_SURE[0] <= s["tahmini_sure_sn"] <= SAHNE_SURE[1]:
                hatalar.append(f"{s['sahne_id']}: tahmini_sure_sn {s['tahmini_sure_sn']}, kısa formatta sahne "
                               f"{SAHNE_SURE[0]}–{SAHNE_SURE[1]} sn olmalı")
    toplam = sum(s["tahmini_sure_sn"] for s in sahneler)
    hedef = plan["hedef_sure_sn"]
    sapma = abs(toplam - hedef) / hedef
    if sapma > sure_toleransi:
        hatalar.append(
            f"sahne süreleri toplamı {toplam} sn, hedef {hedef} sn "
            f"(sapma %{sapma * 100:.0f} > %{sure_toleransi * 100:.0f})"
        )

    # 7) Tür oranları
    for yer, oranlar in [("tur_karisimi", plan["tur_karisimi"])] + [
        (f"{s['sahne_id']}.tur_etiketi", s["tur_etiketi"]) for s in sahneler if s.get("tur_etiketi")
    ]:
        top = sum(oranlar.values())
        if abs(top - 1.0) > 0.05:
            uyarilar.append(f"{yer} toplamı {top:.2f}; ~1.0 olmalı")

    # 8) Kadro kaydıyla ilk görünüş tutarlılığı
    if kadro is not None:
        for k in plan["karakterler"]:
            kid, ilk = k["karakter_id"], k["dizide_ilk_gorunus"]
            if ilk and kid in kadro:
                hatalar.append(f"'{kid}' ilk görünüş işaretli ama kadro kaydında zaten tanıtılmış")
            if not ilk and kid not in kadro and k["rol"] != "figuran":
                uyarilar.append(f"'{kid}' kadro kaydında yok ama ilk görünüş işaretli değil")

    # 9) Yeni mekan ↔ bible değişikliği
    degisen = {d.get("hedef_id") for d in plan.get("bible_degisiklikleri", [])}
    for m in plan["mekanlar"]:
        if m.get("yeni_mi") and m["mekan_id"] not in degisen:
            uyarilar.append(f"mekan '{m['mekan_id']}' yeni işaretli ama bible_degisiklikleri'nde yok")

    return hatalar, uyarilar


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Senaryo LLM bölüm planı doğrulayıcı")
    ap.add_argument("plan", type=Path)
    ap.add_argument("--kadro", type=Path, help="Tanıtılmış karakter kimliklerinin JSON listesi")
    ap.add_argument("--sure-toleransi", type=float, default=0.2)
    args = ap.parse_args(argv)

    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        kadro = set(json.loads(args.kadro.read_text(encoding="utf-8"))) if args.kadro else None
    except (OSError, json.JSONDecodeError) as e:
        print(f"dosya okunamadı: {e}", file=sys.stderr)
        return 2

    hatalar, uyarilar = dogrula(plan, kadro, args.sure_toleransi)
    for h in hatalar:
        print(f"HATA   {h}")
    for u in uyarilar:
        print(f"UYARI  {u}")
    print(f"\n{len(hatalar)} hata, {len(uyarilar)} uyarı -> {'REDDEDİLDİ' if hatalar else 'GEÇTİ'}")
    return 1 if hatalar else 0


if __name__ == "__main__":
    sys.exit(main())
