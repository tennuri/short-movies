"""Shot list modülü: sahne senaryosunu video modelinin üreteceği planlara böler.

Komutlar:
  prompt     sahne senaryosu (+ tür ayarları) -> Shot list LLM mesajları
  isle       LLM cevabını doğrula, video prompt'larını ekle -> shots_<sahne>.json
  birlestir  sahne shot dosyalarını bölüm dosyasına birleştir (mevcut bolum1.json formatı)

Kullanım:
    python shot_list.py prompt sahne.json --tur tur_ayarlari.json
    python shot_list.py isle cevap.json sahne.json --tur tur_ayarlari.json --cikti shots_S02.json
    python shot_list.py birlestir plan.json shots_S02.json shots_S03.json --cikti bolum1.json

Pipeline içinden:
    from shot_list import prompt_olustur, dogrula_shot, video_hazirla, birlestir

Çıkış kodu (isle): 0 geçti, 1 hata var, 2 dosya okunamadı.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import jsonschema

import sureklilik

KLASOR = Path(__file__).parent
SEMA = KLASOR / "shot_list.schema.json"
SISTEM = KLASOR / "shot_sistem_prompt.md"

KONUSMA_HIZI = 1.6          # saniyede kelime (Piper dfki ölçümü: Kaşağı v3 repliği 2,3 ile 4,4 sn yerine 2,8 sn'ye sığdırılmıştı)
SURE_TOLERANSI = 0.25
AZAMI_PLAN_SN: float | None = None  # 2026-11-29: kullanıcı isteği, plan süresine üst sınır yok
GENIS_KADRAJ = {"extreme wide shot", "wide shot", "medium wide shot"}
KAMERA_TERIMI = re.compile(
    r"\b(close-up|closeup|wide shot|medium shot|zoom|pan|tilt|dolly|tracking shot|camera|frame|shot)\b", re.I
)
TURKCE_HARF = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
# Senaryodaki Türkçe nesne adları LLM'in İngilizce alanlarına sızıyor (Kaşağı S02: 3 turda düzelmedi); kesin karşılıklar kodda
INGILIZCE_NESNE = [(re.compile(r"\b[Kk]aşağ\w*"), "curry comb"), (re.compile(r"\b[Ss]andığ\w*|\b[Ss]andık\w*"), "chest"),
                   (re.compile(r"\b[Yy]emlik\w*"), "manger"), (re.compile(r"\b[Aa]hır\w*"), "stable"),
                   (re.compile(r"\b[Dd]ere\b"), "stream"), (re.compile(r"\b[Kk]apı\w*"), "door")]


def ingilizce_nesne(cevap: dict) -> dict:
    """shots[].action/lighting/audio içindeki bilinen Türkçe nesne adlarını İngilizce karşılığına çevirir (yerinde)."""
    for sh in cevap.get("shots", []):
        for alan in ("action", "lighting", "audio"):
            if isinstance(sh.get(alan), str):
                for rx, en in INGILIZCE_NESNE:
                    sh[alan] = rx.sub(en, sh[alan])
    return cevap
# Kadraj dışı olaya atıf: "At the scream, ...", "After she runs ..." (shot_sistem_prompt kural 5). Olay önce kendi planında görünmeli.
KADRAJ_DISI_ATIF = re.compile(r"^\s*(at the|after|following|upon|in response to|as soon as|once)\b", re.I)
# Belirsiz özne: olayın kaynağı görünmüyor ve kimin olduğu söylenmiyor (In His Shadows: "a voice comes from above him",
# "a woman's hand slides into the light", "follows something moving"). Karakter adıyla anılmalı, kadrajda görünmeli.
BELIRSIZ_OZNE = re.compile(
    r"\b(a voice|someone|somebody|something (?:moving|approaching|stirring)|an? (?:woman|man|person|figure)'s (?:hand|voice|arm|silhouette))\b",
    re.I)


def _oku(yol: Path) -> str:
    return yol.read_text(encoding="utf-8")


def _kelime(metin: str) -> int:
    return len(metin.split())


def _tur_sahnesi(tur_ayarlari: dict | None, sahne_id: str) -> dict | None:
    if not tur_ayarlari:
        return None
    return next((s for s in tur_ayarlari["sahneler"] if s["sahne_id"] == sahne_id), None)


# ---------------------------------------------------------------- 1) prompt

REPLIK_TEPKI_SN = 0.8  # replik süresine eklenen tepki payı
PLAN_BASINA_SATIR = 1  # bir kaynak satır en çok bu kadar plana bölünür (v5 tek satır için 3-4 plan öneriyordu; 2 iken Kaşağı b01 screenplay 133 sn → shot list 198 sn şişti, jüri 5,56)
SAHNE_SURE_CARPANI = 1.35  # shot list sahne süresi, screenplay tahmini toplamının en çok bu katı
INSERT_ZINCIRI_SN = 6.0  # repliksiz, dış sessiz art arda planların toplamı (jüri: 9,5 sn insert zinciri)
AKSIYON_PLAN = 2  # bir planın taşıyabileceği en çok aksiyon satırı


def sahne_karakterleri(sahne: dict | None) -> set[str]:
    return {k for s in (sahne or {}).get("satirlar", []) for k in s.get("karakter_idler", [])} | {
        s["karakter_id"] for s in (sahne or {}).get("satirlar", []) if s.get("tip") == "diyalog"}


def iskelet_duz(iskelet: list[dict], sahne: dict | None = None) -> list[dict]:
    """s2s_oneri.json 'yapi' (beat -> çekimler) -> düz plan listesi: her plan satır aralığı + kamera alanları.
    Plan başına tek replik kuralı: bir beat'teki diyalog satırı çekimden fazlaysa, beat'in son çekiminin kamerasıyla
    ek plan açılır (kural katmanı; v5'in kamera kararı korunur)."""
    diyalog = {x["satir_no"] for x in (sahne or {}).get("satirlar", []) if x["tip"] == "diyalog"}
    aksiyon = {x["satir_no"] for x in (sahne or {}).get("satirlar", []) if x["tip"] == "aksiyon"}
    planlar = []
    for b in iskelet:
        a, z = b["satirlar"]
        # 2026-11-30: In His Shadows b01 — 4 aksiyon tek plana sıkışınca çığlık/kaçış gibi olaylar kayboldu
        gerek = max(sum(1 for n in range(a, z + 1) if n in diyalog),
                    -(-sum(1 for n in range(a, z + 1) if n in aksiyon) // AKSIYON_PLAN))
        # Kaşağı b01: v5 aynı kamerayla ardışık planlar öneriyor, tek an küçük varyasyonlarla uzuyor ("17 sn aynı
        # bekleyiş"). Kamera ve kadrajı birebir aynı ardışık çekimler, satır kapasitesi izin verdiği kadar tek plana iner.
        sade: list[dict] = []
        fazla = len(b["cekimler"]) - gerek
        for c in b["cekimler"]:
            onceki = sade[-1] if sade else None
            if (fazla > 0 and onceki and
                    all(onceki[k] == c[k] for k in ("size", "angle", "movement", "characters"))):
                fazla -= 1
                continue
            sade.append(c)
        # Tek satır için 3-4 plan (Kaşağı S02 17-20: 13 sn) tempoyu öldürüyor: fazla planlar atılır (son plan kalır)
        sinir = max(gerek, PLAN_BASINA_SATIR * (z - a + 1))
        while len(sade) > sinir:
            sade.pop(len(sade) - 2 if len(sade) > 2 else 0)
        eksik = gerek - len(sade)
        cekimler = sade + [dict(sade[-1], kural="replik") for _ in range(max(eksik, 0))]
        planlar += [dict(c, satirlar=b["satirlar"]) for c in cekimler]
    if sahne:  # v5 sahnede olmayan karakter önerebiliyor (Kaşağı v3 S02: Dadaruh odada değil); iskeletten düşer
        var = sahne_karakterleri(sahne)
        for p in planlar:
            p["characters"] = [k for k in p["characters"] if k in var]
    return planlar


def iskelet_metni(planlar: list[dict]) -> str:
    satir = []
    for i, c in enumerate(planlar, 1):
        a, z = c["satirlar"]
        kim = ", ".join(c["characters"]) or "kimse (nesne/mekân)"
        satir.append(f"Plan {i}: satır {a}" + (f"–{z}" if z != a else "") +
                     f" | size: {c['size']} | angle: {c['angle']} | movement: {c['movement']} | characters: {kim}")
    return "\n".join(satir)


def satir_karakterleri(sh: dict, sahne: dict | None) -> list[str]:
    """Planın kaynak satırlarında görünen karakterler: aksiyon satırının özneleri ve ekranda konuşanlar.
    v5 yalnızca film verisinden kişi tahmin eder; senaryoda adı geçen karakter kadrajdan düşebiliyordu
    (In His Shadows S03: muhbir hiçbir planda yok, repliği "yukarıdan bir ses" oldu)."""
    satirlar = {s["satir_no"]: s for s in (sahne or {}).get("satirlar", [])}
    kim: list[str] = []
    for n in sh.get("kaynak_satirlar", []):
        s = satirlar.get(n, {})
        if s.get("tip") == "aksiyon":
            kim += s.get("karakter_idler", [])
        elif s.get("tip") == "diyalog" and s.get("ses_kaynagi", "ekranda") == "ekranda":
            kim.append(s["karakter_id"])
    return kim


def iskeleti_uygula(cevap: dict, planlar: list[dict], sahne: dict | None = None) -> dict:
    """Kamera alanları v5'ten gelir; LLM değiştirmiş olsa bile iskelete geri yazılır. sahne verilirse planın
    kaynak satırlarında görünen ama v5 kadrajında olmayan karakterler eklenir."""
    for sh, c in zip(cevap.get("shots", []), planlar):
        sh["size"], sh["angle"], sh["movement"] = c["size"], c["angle"], c["movement"]
        var = sahne_karakterleri(sahne) if sahne else None
        v5 = [k for k in c["characters"] if var is None or k in var]
        sh["characters"] = list(dict.fromkeys(v5 + satir_karakterleri(sh, sahne)))
        d = sh.get("dialogue") or {}
        if sh.get("lip_sync") and sh["size"] in GENIS_KADRAJ:
            sh["size"] = "medium close-up"  # konuşan yüz okunmalı: v5'in geniş kadrajı replik planında yakınlaştırılır
        if sh.get("lip_sync") and d.get("speaker") not in sh["characters"]:
            sh["lip_sync"] = False  # konuşan v5 kadrajında değil: replik ekran dışından duyulur
        elif d.get("line") and d.get("speaker") in sh["characters"] and sahne:
            # Konuşan kadrajdaysa ve replik 'ekranda' ise ses ekran dışından gelmez (prompt "a voice off-screen" der ve
            # kadrajdaki kişiyle çelişir): lip_sync açılır. İç ses / telefon / ekran dışı satırlar olduğu gibi kalır.
            kaynak = {x["satir_no"]: x for x in sahne.get("satirlar", [])}
            if any(kaynak.get(n, {}).get("tip") == "diyalog" and kaynak[n].get("replik", "").strip() == d["line"].strip()
                   and kaynak[n].get("ses_kaynagi", "ekranda") == "ekranda" for n in sh.get("kaynak_satirlar", [])):
                sh["lip_sync"] = True
    return cevap


def prompt_olustur(sahne: dict, tur_ayarlari: dict | None = None,
                   azami_plan_sn: float | None = AZAMI_PLAN_SN, kamera_onerisi: str | None = None,
                   iskelet: list[dict] | None = None, onceki_plan: dict | None = None,
                   juri_notlari: list[str] | None = None, kurulum: bool = False) -> dict[str, str]:
    sistem = _oku(SISTEM).replace("{{SEMA}}", _oku(SEMA).strip())
    b = sahne["baslik_satiri"]
    parcalar = [
        f"# Sahne {sahne['sahne_id']} — {b['ic_dis']} {b['mekan_id']}, {b['zaman']}",
        "Plan süreleri serbest: her plan, aksiyon ya da replik tamamlanana kadar sürer (sabit süre ya da toplam süre hedefi yok)."
        + (f" azami_plan_sn: {azami_plan_sn}" if azami_plan_sn else ""),
    ]
    t = _tur_sahnesi(tur_ayarlari, sahne["sahne_id"])
    if t:
        parcalar.append(
            f"Tür ayarları: baskın {t['baskin_tur']}, enerji {t['enerji']}, "
            f"önerilen kamera: {t['video_prompt_eki']}"
        )
    if onceki_plan:  # sahneler arası süreklilik: önceki sahne bittiği yerden başlasın
        parcalar += ["", "# Önceki sahnenin son planı (süreklilik)", "",
                     f"{onceki_plan.get('scene', '?')} ({onceki_plan.get('location', '?')}): "
                     f"{onceki_plan.get('action', '')} Kadrajda: {', '.join(onceki_plan.get('characters', [])) or '-'}. "
                     "Bu sahne aynı yerde ve zamanda sürüyorsa karakterlerin konumu, kıyafeti ve elindekiler bu plandan "
                     "devam eder; mekân ya da zaman değişiyorsa ilk plan geçişi görünür kılar (ör. girişi ya da yeni "
                     "mekânı gösteren geniş plan)."]
    if kurulum:  # sureklilik.kurulum_gerekli: yeni yer/zaman
        parcalar += ["", "Bu sahne yeni bir yerde ya da zamanda açılıyor: plan 1 kurulum planıdır (wide shot, eye level). "
                     "Plan 1'in action'ı mekânı ve o an orada bulunan herkesi gösterir; ayrıntı ve yüzler sonraki planlarda."]
    if juri_notlari:  # önceki sürümün 2. jüri notları: aynı hataları tekrarlama
        parcalar += ["", "# Önceki sürümün jüri notları (bu sahneyi ilgilendirenler; plan numaraları eski sürümündür)", ""]
        parcalar += [f"- {n}" for n in juri_notlari]
        parcalar += ["Bu notları plan sayısı, büyüklük, açı ve süre kararlarında dikkate al; replik metnini ve sırasını değiştirme."]
    parcalar += ["", "# Senaryo satırları", ""]
    for s in sahne["satirlar"]:
        no = s["satir_no"]
        if s["tip"] == "aksiyon":
            kim = ", ".join(s.get("karakter_idler", [])) or "-"
            parcalar.append(f"{no}. [aksiyon | {s['tahmini_sure_sn']} sn | görünen: {kim}] {s['metin']}")
        elif s["tip"] == "diyalog":
            ek = f", {s['yonerge']}" if s.get("yonerge") else ""
            kaynak = s.get("ses_kaynagi", "ekranda")
            parcalar.append(
                f"{no}. [diyalog | {s['tahmini_sure_sn']} sn | {s['karakter_id']} | ton: {s['ton']}{ek} | {kaynak}] "
                f"\"{s['replik']}\""
            )
        else:
            parcalar.append(f"{no}. [geçiş] {s['gecis']}")
    if iskelet:  # 2026-11-29 kullanıcı: çekim bölmeyi tamamen v5 yapar (sayı, sıra, satır grupları, kamera, kadraj)
        parcalar += [
            "", f"# Sabit plan iskeleti (script2shot v5) — tam {len(iskelet)} plan", "",
            f"Plan sayısı, sırası, size/angle/movement ve characters AŞAĞIDAKİ GİBİDİR; değiştirme, plan ekleme ya da "
            f"silme. `shots` dizisi tam {len(iskelet)} elemanlı olur ve sırası bu listeyle aynıdır. Sen yalnızca "
            "action, lighting, audio, dialogue, voiceover, lip_sync, duration_s ve kaynak_satirlar alanlarını doldurursun. "
            "kaynak_satirlar planın satır aralığından seçilir. Aynı satıra düşen ardışık planlar aynı anın farklı "
            "açılarıdır: aksiyonu bu planlara sırayla paylaştır, her biri o anın bir parçasını göstersin. Her diyalog "
            "satırı, o satırı kapsayan planlardan tam birinin dialogue alanına gider. Süre serbesttir.",
            iskelet_metni(iskelet),
        ]
    elif kamera_onerisi:  # script2shot v5 (script2shot_kopru.py): film verisiyle eğitilmiş kamera planı
        parcalar += [
            "", "# Kamera önerisi (script2shot v5)", "",
            "Gerçek film çekimleriyle eğitilmiş modelin bu sahne için önerdiği planlar. Bunu yalnızca boy/açı/hareket "
            "ve kadrajdakiler için kullan; plan sayısını ondan alma. Film kesme hızındaki küçük planları anlamlı, "
            "tamamlanmış anlara birleştir; diyalog ve şema kuralları önceliklidir.",
            kamera_onerisi,
        ]
    parcalar += ["", "action, lighting ve audio tamamen İngilizce yazılır: nesne ve yer adlarını da çevir "
                 "(kaşağı = curry comb, sandık = chest, yemlik = manger, ahır = stable); Türkçe harf ve kelime kalmasın."]
    senaryo_sn = sum(x.get("tahmini_sure_sn") or 0 for x in sahne["satirlar"] if x["tip"] != "gecis")
    if senaryo_sn:
        parcalar += ["", "# Süre bütçesi", "",
                     f"Sahnenin tüm planlarının toplamı en çok {SAHNE_SURE_CARPANI * senaryo_sn:.0f} sn olmalı (senaryo tahmini "
                     f"{senaryo_sn:g} sn). Replik planı en az kelime/{KONUSMA_HIZI:g} + {REPLIK_TEPKI_SN:g} sn sürer; kalan planlar "
                     f"(aksiyon, insert) 2–3 sn. Önce replik planlarının süresini yaz, kalan bütçeyi diğer planlara böl; art arda "
                     f"replik ve dış sesi olmayan INSERT planlarının toplamı {INSERT_ZINCIRI_SN:g} sn'yi geçmesin (plan başına en az 1,5 sn)."]
    parcalar += [
        "",
        f"Bu sahneyi planlara böl. dizi_id \"{sahne['dizi_id']}\", bolum_no {sahne['bolum_no']}, "
        f"sahne_id \"{sahne['sahne_id']}\". Yalnızca JSON döndür.",
    ]
    return {"system": sistem.strip() + "\n", "user": "\n".join(parcalar)}


# ---------------------------------------------------------------- 2) doğrula

def dogrula_shot(cevap: dict, sahne: dict, azami_plan_sn: float | None = AZAMI_PLAN_SN,
                 iskelet: list[dict] | None = None) -> tuple[list[str], list[str]]:
    hatalar: list[str] = []
    uyarilar: list[str] = []

    sema = json.loads(_oku(SEMA))
    sema_hatalari = sorted(jsonschema.Draft202012Validator(sema).iter_errors(cevap),
                           key=lambda e: list(map(str, e.path)))
    for e in sema_hatalari:
        hatalar.append(f"şema: {'/'.join(map(str, e.path)) or '(kök)'}: {e.message}")
    if sema_hatalari:
        return hatalar, uyarilar

    for alan in ("dizi_id", "bolum_no", "sahne_id"):
        if cevap[alan] != sahne[alan]:
            hatalar.append(f"{alan} sahne senaryosuyla eşleşmiyor")

    shots = cevap["shots"]
    if iskelet and len(shots) != len(iskelet):
        hatalar.append(f"plan sayısı {len(shots)}, v5 iskeleti {len(iskelet)} plan; tam {len(iskelet)} plan olmalı")
    satirlar = {s["satir_no"]: s for s in sahne["satirlar"]}
    icerik = {n for n, s in satirlar.items() if s["tip"] != "gecis"}
    diyaloglar = {n: s for n, s in satirlar.items() if s["tip"] == "diyalog"}
    sahnedeki_karakterler = {k for s in sahne["satirlar"] for k in s.get("karakter_idler", [])} | {
        s["karakter_id"] for s in diyaloglar.values()
    }

    if [s["shot"] for s in shots] != list(range(1, len(shots) + 1)):
        hatalar.append("shot numaraları 1'den başlayıp kesintisiz artmalı")

    kapsanan: set[int] = set()
    replik_sayaci: dict[int, int] = {}
    for sh in shots:
        no = sh["shot"]
        if sh["scene"] != sahne["sahne_id"]:
            hatalar.append(f"shot {no}: scene '{sh['scene']}' ≠ {sahne['sahne_id']}")
        if sh["location"] != sahne["baslik_satiri"]["mekan_id"]:
            hatalar.append(f"shot {no}: location '{sh['location']}' sahnenin mekânı değil")
        for k in sh["characters"]:
            if k not in sahnedeki_karakterler:
                hatalar.append(f"shot {no}: '{k}' bu sahnede yok")
        for n in sh["kaynak_satirlar"]:
            if n not in satirlar:
                hatalar.append(f"shot {no}: kaynak satır {n} senaryoda yok")
            elif satirlar[n]["tip"] == "gecis":
                uyarilar.append(f"shot {no}: kaynak satır {n} bir geçiş")
            kapsanan.add(n)

        d = sh["dialogue"]
        if d:
            eslesen = [n for n in sh["kaynak_satirlar"] if n in diyaloglar
                       and diyaloglar[n]["replik"] == d["line"] and diyaloglar[n]["karakter_id"] == d["speaker"]]
            if not eslesen:
                hatalar.append(f"shot {no}: replik senaryodaki hiçbir diyalogla birebir eşleşmiyor: \"{d['line']}\"")
            for n in eslesen:
                replik_sayaci[n] = replik_sayaci.get(n, 0) + 1
            gereken = _kelime(d["line"]) / KONUSMA_HIZI
            if sh["duration_s"] < gereken + REPLIK_TEPKI_SN - 0.05:  # jüri: 2-2,5 sn'lik replik planında söz ve tepki sığmıyor
                hatalar.append(f"shot {no}: {sh['duration_s']:g} sn, replik ve tepkisi için en az "
                               f"{gereken + REPLIK_TEPKI_SN:.1f} sn gerekli")
            if sh["lip_sync"] and d["speaker"] not in sh["characters"]:
                hatalar.append(f"shot {no}: lip_sync açık ama konuşan '{d['speaker']}' kadrajda değil")
            kaynak = next((diyaloglar[n].get("ses_kaynagi", "ekranda") for n in eslesen), "ekranda")
            if sh["lip_sync"] and kaynak != "ekranda":
                hatalar.append(f"shot {no}: replik '{kaynak}' ama lip_sync açık")
            if sh["lip_sync"] and sh["size"] in GENIS_KADRAJ:
                uyarilar.append(f"shot {no}: lip_sync açık ama kadraj geniş ({sh['size']})")
            if not sh["lip_sync"] and kaynak == "ekranda" and d["speaker"] in sh["characters"]:
                uyarilar.append(f"shot {no}: konuşan kadrajda ama lip_sync kapalı")
        elif sh["lip_sync"]:
            hatalar.append(f"shot {no}: diyalog yok ama lip_sync açık")
        if d and (sh.get("voiceover") or "").strip() == d["line"].strip():
            hatalar.append(f"shot {no}: aynı metin hem dialogue hem voiceover'da; yalnızca dialogue'a yaz, voiceover boş kalsın")

        if sh["duration_s"] < 1.5:  # LTX 1 sn altı planı okuyamaz, derinlik rehberi de 4-5 kareye iner
            hatalar.append(f"shot {no}: {sh['duration_s']:g} sn, plan en az 1,5 sn olmalı; komşu planla birleştir")
        if azami_plan_sn and sh["duration_s"] > azami_plan_sn:
            uyarilar.append(f"shot {no}: {sh['duration_s']:g} sn, azami {azami_plan_sn:g} sn; bölünmeli")
        aksiyon_sayisi = sum(1 for n in sh["kaynak_satirlar"] if satirlar.get(n, {}).get("tip") == "aksiyon")
        if aksiyon_sayisi > AKSIYON_PLAN:  # 2026-11-30 In His Shadows b01: 4 aksiyon tek plana sıkışınca olaylar kayboldu
            hatalar.append(f"shot {no}: {aksiyon_sayisi} aksiyon satırı tek planda, en çok {AKSIYON_PLAN}; planı böl")
        beklenen = sum(satirlar[n].get("tahmini_sure_sn") or 0 for n in sh["kaynak_satirlar"] if n in satirlar)
        if beklenen and sh["duration_s"] > max(6.0, 2 * beklenen + 2):  # Kaşağı: aynı an plan boyunca uzatılıyordu
            hatalar.append(f"shot {no}: {sh['duration_s']:g} sn, kaynak satırların tahmini süresi {beklenen:g} sn; "
                           "an gereğinden uzatılmış, süreyi kısalt (jüri uzayan anları reddediyor)")
        belirsiz = BELIRSIZ_OZNE.search(sh["action"])
        if belirsiz:
            hatalar.append(f"shot {no}: action'da belirsiz özne '{belirsiz.group(0)}'; kişiyi adıyla an ve characters'a ekle "
                           "(kadrajda görünmeyen kaynak yok)")
        if KADRAJ_DISI_ATIF.match(sh["action"]):
            hatalar.append(f"shot {no}: action kadraj dışı bir olaya atıfla başlıyor ('{sh['action'][:40]}'); "
                           "o olayı önce kendi planında göster")
        terim = KAMERA_TERIMI.search(sh["action"])
        if terim:
            uyarilar.append(f"shot {no}: action içinde kamera terimi '{terim.group(0)}'")
        for alan in ("action", "lighting", "audio"):
            if TURKCE_HARF.search(sh[alan]):
                hatalar.append(f"shot {no}: {alan} Türkçe yazılmış; video modeli için İngilizce yaz")

    senaryo_sn = sum(x.get("tahmini_sure_sn") or 0 for x in sahne["satirlar"] if x["tip"] != "gecis")
    plan_sn = sum(sh["duration_s"] for sh in shots)
    # Replik planlarının alt sınırı (kelime/KONUSMA_HIZI + tepki) ve repliksiz plan başına 2 sn tabandır: sınır bunların altına
    # inemez (Kaşağı S01: 40 sn × 1,35 = 54 sn, replik alt sınırları ~29 sn, 18+ plan; doğrulayıcılar birbiriyle çelişti)
    taban = sum(_kelime(sh["dialogue"]["line"]) / KONUSMA_HIZI + REPLIK_TEPKI_SN if sh.get("dialogue") else 2.0 for sh in shots)
    sinir_sn = max(SAHNE_SURE_CARPANI * senaryo_sn, taban * 1.1)
    if senaryo_sn and plan_sn > sinir_sn:
        hatalar.append(f"planların toplamı {plan_sn:g} sn, senaryonun tahmini {senaryo_sn:g} sn (en çok "
                       f"{sinir_sn:.0f} sn); süreleri kısalt, an uzatma")
    # Zincir yalnız art arda INSERT planlarını sayar (jüri: 9,5 sn insert zinciri); aksiyon/yüz planları hikâyeyi taşır ve
    # zinciri keser. Sınır, zincirdeki plan sayısı × 1,5 sn'nin altına inemez (alt süre kuralıyla çelişmesin).
    zincir, zincir_n = 0.0, 0
    for sh in shots:
        if sh.get("dialogue") or (sh.get("voiceover") or "").strip() or sh["size"] != "insert":
            zincir, zincir_n = 0.0, 0
            continue
        zincir += sh["duration_s"]
        zincir_n += 1
        azami = max(INSERT_ZINCIRI_SN, 1.5 * zincir_n)
        if zincir > azami:
            hatalar.append(f"shot {sh['shot']}: replik ve dış ses olmadan art arda insert planları {zincir:g} sn (en çok "
                           f"{azami:g}); insert planlarını kısalt ya da birleştir")
            zincir, zincir_n = 0.0, 0

    # Sıra: planlar senaryo sırasını izler. Bir planın ilk satırı öncekinden geriye gidemez ve replikler sırayla
    # söylenir (In His Shadows S01: 9→[14,15] sonra 10→[12,13,16]; S03: "Lütfen... burada değil", "Otur"dan sonra çıktı).
    onceki_bas = None
    for sh in shots:
        if sh["kaynak_satirlar"]:
            bas = min(sh["kaynak_satirlar"])
            if onceki_bas is not None and bas < onceki_bas:
                hatalar.append(f"shot {sh['shot']}: kaynak satırlar {sorted(sh['kaynak_satirlar'])} önceki planın "
                               f"başladığı satırdan ({onceki_bas}) geriye gidiyor; planlar senaryo sırasını izlemeli")
            onceki_bas = bas if onceki_bas is None else max(onceki_bas, bas)
    son_replik = 0
    for sh in shots:
        d = sh["dialogue"]
        if not d:
            continue
        no_ = min((n for n in sh["kaynak_satirlar"] if n in diyaloglar and diyaloglar[n]["replik"] == d["line"]), default=None)
        if no_ is not None:
            if no_ < son_replik:
                hatalar.append(f"shot {sh['shot']}: {no_}. satırdaki replik {son_replik}. satırdan sonra geliyor; "
                               "replikler senaryo sırasıyla söylenmeli")
            son_replik = max(son_replik, no_)
    kadrajdakiler = {k for sh in shots for k in sh["characters"]}
    for n, s in diyaloglar.items():
        if s.get("ses_kaynagi", "ekranda") == "ekranda" and s["karakter_id"] not in kadrajdakiler:
            hatalar.append(f"diyalog satırı {n}: konuşan '{s['karakter_id']}' ekranda konuşuyor ama sahnede hiçbir "
                           "planın characters alanında yok")
            break

    for n in sorted(icerik - kapsanan):
        hatalar.append(f"senaryo satırı {n} hiçbir planda yok")
    for n in sorted(diyaloglar):
        sayi = replik_sayaci.get(n, 0)
        if sayi == 0:
            hatalar.append(f"diyalog satırı {n} hiçbir planın dialogue alanında yok")
        elif sayi > 1:
            hatalar.append(f"diyalog satırı {n} {sayi} planda tekrarlanıyor")

    # 2026-11-29: toplam süre hedefi kaldırıldı (kullanıcı: "ne kadar sürmesi gerekiyorsa o kadar sürsün")

    # Süreklilik (sureklilik.py): planlar iç içe geçmez, sahneye girmemiş kişi kadrajda olmaz, uydurma zaman atlaması yok
    hatalar += sureklilik.dogrula(cevap, sahne)

    boyutlar = [sh["size"] for sh in shots]
    for i in range(len(boyutlar) - 2):
        if boyutlar[i] == boyutlar[i + 1] == boyutlar[i + 2]:
            uyarilar.append(f"shot {i + 1}-{i + 3}: üç plan üst üste '{boyutlar[i]}'")
    return hatalar, uyarilar


# ---------------------------------------------------------------- 3) video için hazırla

# Proje başına video istemi eki (proje.json "video_prompt_eki", ör. "all characters fully clothed"); watcher ayarlar.
VIDEO_PROMPT_EKI = ""


def video_hazirla(cevap: dict, tur_ayarlari: dict | None = None, sahne: dict | None = None,
                  adlar: dict[str, str] | None = None) -> dict:
    """Her plana video_prompt ve sahne içi zaman çizelgesi ekler. Sahnenin ana ikilisine sabit ekran tarafı ve tek
    kişilik planlarda karşı tarafa bakış (sureklilik.ekran_yonu_ekle) planın 'ekran_yonu' alanına ve prompt'a girer."""
    t = _tur_sahnesi(tur_ayarlari, cevap["sahne_id"])
    sureklilik.ekran_yonu_ekle(cevap["shots"], sahne)
    # uslup_eki kamera tarifini içermez; planın kendi movement'ı geçerli olur.
    uslup = (t.get("uslup_eki") or t["video_prompt_eki"]) if t else ""
    zaman = 0.0
    shots = []
    for sh in cevap["shots"]:
        kamera = f"{sh['size']}, {sh['angle']}, {sh['movement']}"
        yon = sureklilik.yon_cumlesi(sh.get("ekran_yonu") or {}, adlar or {})
        parcalar = [p for p in (uslup, kamera, sh["action"], yon, sh["lighting"], VIDEO_PROMPT_EKI,
                                "vertical 9:16, no on-screen text") if p]
        yeni = dict(sh)
        yeni["video_prompt"] = ". ".join(parcalar)
        yeni["start_s"] = round(zaman, 2)
        zaman += sh["duration_s"]
        yeni["end_s"] = round(zaman, 2)
        yeni["lora"] = t["lora"] if t else []
        shots.append(yeni)
    return {**{k: cevap[k] for k in ("schema_version", "dizi_id", "bolum_no", "sahne_id")}, "shots": shots}


def birlestir(plan: dict, sahne_shotlari: list[dict]) -> dict:
    """Bölüm sırasına göre birleştirir; mevcut bolum1.json formatı (ep, title, shots)."""
    sira = {s["sahne_id"]: i for i, s in enumerate(plan["sahneler"])}
    eksik = [s["sahne_id"] for s in sahne_shotlari if s["sahne_id"] not in sira]
    if eksik:
        raise ValueError(f"planda olmayan sahne: {', '.join(eksik)}")
    shots, zaman, no = [], 0.0, 1
    for blok in sorted(sahne_shotlari, key=lambda b: sira[b["sahne_id"]]):
        for sh in blok["shots"]:
            yeni = dict(sh)
            yeni["sahne_ici_shot"] = sh["shot"]
            yeni["shot"] = no
            yeni["start_s"] = round(zaman, 2)
            zaman += sh["duration_s"]
            yeni["end_s"] = round(zaman, 2)
            # kurgu.py altyazı zamanlarını orig_start_s/orig_end_s'den okur; burada planlanan zaman çizelgesi.
            yeni["orig_start_s"], yeni["orig_end_s"] = yeni["start_s"], yeni["end_s"]
            shots.append(yeni)
            no += 1
    return {"ep": plan["bolum_no"], "title": plan["bolum_basligi"], "dizi_id": plan["dizi_id"], "shots": shots}


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Shot list modülü")
    alt = ap.add_subparsers(dest="komut", required=True)
    p1 = alt.add_parser("prompt")
    p1.add_argument("sahne", type=Path)
    p1.add_argument("--tur", type=Path)
    p2 = alt.add_parser("isle")
    p2.add_argument("cevap", type=Path)
    p2.add_argument("sahne", type=Path)
    p2.add_argument("--tur", type=Path)
    p2.add_argument("--cikti", type=Path)
    p3 = alt.add_parser("birlestir")
    p3.add_argument("plan", type=Path)
    p3.add_argument("shotlar", type=Path, nargs="+")
    p3.add_argument("--cikti", type=Path, required=True)
    args = ap.parse_args(argv)

    oku = lambda p: json.loads(_oku(p)) if p else None
    try:
        if args.komut == "prompt":
            m = prompt_olustur(oku(args.sahne), oku(args.tur))
            print("===== SYSTEM =====\n" + m["system"] + "\n===== USER =====\n" + m["user"])
            return 0
        if args.komut == "birlestir":
            bolum = birlestir(oku(args.plan), [oku(p) for p in args.shotlar])
            args.cikti.write_text(json.dumps(bolum, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{len(bolum['shots'])} plan, {bolum['shots'][-1]['end_s']:g} sn -> {args.cikti}")
            return 0
        cevap, sahne, tur = oku(args.cevap), oku(args.sahne), oku(args.tur)
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"hata: {e}", file=sys.stderr)
        return 2

    for n in sureklilik.uygula(cevap, sahne):
        print(f"SÜREKLİLİK  {n}")
    hatalar, uyarilar = dogrula_shot(cevap, sahne)
    for x in hatalar:
        print(f"HATA   {x}")
    for x in uyarilar:
        print(f"UYARI  {x}")
    if hatalar:
        print(f"\n{len(hatalar)} hata -> REDDEDİLDİ")
        return 1
    hazir = video_hazirla(cevap, tur, sahne)
    for sh in hazir["shots"]:
        d = f" | {sh['dialogue']['speaker']}: \"{sh['dialogue']['line']}\"" if sh["dialogue"] else ""
        print(f"{sh['shot']:>2}. {sh['start_s']:>5.1f}-{sh['end_s']:<5.1f} {sh['size']:<17} {sh['movement']:<13}"
              f"{' LS' if sh['lip_sync'] else '   '}{d}")
    if args.cikti:
        args.cikti.write_text(json.dumps(hazir, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nyazıldı: {args.cikti}")
    print(f"\n0 hata, {len(uyarilar)} uyarı -> GEÇTİ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
