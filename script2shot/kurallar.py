"""Model çıktısına uygulanan kural tabanlı düzeltmeler (eğitim gerektirmez).

1. hedef_cekim_sayisi: sahne uzunluğundan önerilen çekim sayısı.
2. isik_duzelt: sahne başlığındaki saat (DAY/NIGHT/DAWN...) ile çelişen lighting_type'ı düzeltir.
3. talimat_ekle: senaryodaki açık çekim talimatlarını (INSERT, CLOSE ON, POV, WIDE, ANGLE ON)
   listede karşılığı yoksa, metindeki konumuna denk gelen yere zorunlu çekim olarak ekler.
"""
import re

# Eğitim verisinde medyan ~22 kelime/çekim; gerçek film temposuna yaklaşmak için daha sık kesiyoruz.
KELIME_PER_CEKIM = 12


def hedef_cekim_sayisi(fountain, en_az=4, en_cok=30):
    n = len(fountain.split())
    return max(en_az, min(en_cok, round(n / KELIME_PER_CEKIM)))


def sahne_saati(fountain):
    for satir in fountain.splitlines():
        s = satir.strip().upper()
        if s.startswith(("INT", "EXT", "I/E")):
            dis = s.startswith("EXT")
            for anahtar, deger in (("DAWN", "SAFAK"), ("SUNRISE", "SAFAK"), ("DUSK", "SAFAK"),
                                   ("SUNSET", "SAFAK"), ("TWILIGHT", "SAFAK"),
                                   ("NIGHT", "GECE"), ("DAY", "GUNDUZ"), ("MORNING", "GUNDUZ"),
                                   ("AFTERNOON", "GUNDUZ"), ("EVENING", "GECE")):
                if re.search(r"\b" + anahtar + r"\b", s):
                    return deger, dis
            return None, dis
    return None, False


def isik_duzelt(shots, fountain):
    saat, dis = sahne_saati(fountain)
    degisen = 0
    for s in shots:
        lt = s.get("lighting_type")
        yeni = lt
        if saat in ("GUNDUZ", "SAFAK") and lt == "Moonlight":
            yeni = "Daylight"
        elif saat == "GECE" and lt in ("Daylight", "Sunny", "Overcast"):
            yeni = "Moonlight" if dis else "Artificial light"
        if saat == "SAFAK" and lt == "Sunny":
            yeni = "Daylight"
        if yeni != lt:
            s["lighting_type"] = yeni
            s["duzeltme"] = (s.get("duzeltme", "") + f" isik:{lt}->{yeni}").strip()
            degisen += 1
    return degisen


# (desen, şablon çekim, listede karşılık sayılan koşul)
TALIMATLAR = [
    (r"\bINSERT\b",
     {"shot_size": "Extreme Close Up", "camera_angle": "High angle", "shot_framing": "Insert",
      "lens_size": "Medium", "camera_movement": "Static"},
     lambda s: s.get("shot_framing") == "Insert"),
    (r"\b(CLOSE ON|CLOSE UP ON|CLOSEUP|EXTREME CLOSE)\b",
     {"shot_size": "Close Up", "camera_angle": "Eye level", "shot_framing": "Single",
      "lens_size": "Long Lens", "camera_movement": "Static"},
     lambda s: s.get("shot_size") in ("Close Up", "Extreme Close Up")),
    (r"\bPOV\b",
     {"shot_size": "Medium", "camera_angle": "Eye level", "shot_framing": "Single",
      "lens_size": "Medium", "camera_movement": "Handheld"},
     lambda s: False),  # veride POV etiketi yok; her zaman ekle
    (r"\b(WIDE ON|WIDE SHOT|ESTABLISHING)\b",
     {"shot_size": "Wide", "camera_angle": "Eye level", "shot_framing": "Establishing shot",
      "lens_size": "Wide", "camera_movement": "Static"},
     lambda s: s.get("shot_size") in ("Wide", "Extreme Wide")),
]


def talimat_ekle(shots, fountain):
    eklenen = []
    uzunluk = max(1, len(fountain))
    for desen, sablon, karsilik in TALIMATLAR:
        m = re.search(desen, fountain)
        if not m or any(karsilik(s) for s in shots):
            continue
        konum = m.start() / uzunluk
        idx = min(len(shots), round(konum * len(shots)))
        komsu = shots[min(idx, len(shots) - 1)] if shots else {}
        yeni = dict(sablon)
        for k in ("lighting_type", "lighting_condition"):
            if k in komsu:
                yeni[k] = komsu[k]
        yeni["composition"] = "Center"
        son = fountain.find("\n", m.start())
        yeni["kaynak"] = "senaryo: " + fountain[m.start():son if son > 0 else None].strip()[:80]
        shots.insert(idx, yeni)
        eklenen.append(yeni["kaynak"])
    return eklenen


def karakterler(satirlar):
    """Sahnedeki geçerli adlar: konuşanlar + eylemde 'AD (' ile tanıtılan büyük harfli adlar.
    Dönüş: {takma ad -> asıl ad}; çok kelimeli adın ilk kelimesi de (tekse) takma ad olur."""
    asil = []
    for s in satirlar:
        m = re.match(r"^([A-Z][A-Z' .]+?):\s", s)
        if m and not re.match(r"^(INT|EXT|I/E)[ .]", s):
            asil.append(m.group(1).strip())
        asil += [a.strip() for a in re.findall(r"\b([A-Z][A-Z']+(?: [A-Z][A-Z']+)*) \(", s)]
    asil = list(dict.fromkeys(a for a in asil if a not in ("INT", "EXT")))
    # çok kelimeli ad (BARIS AK) ilk kelimesi tekse kısa biçime (BARIS) indirgenir
    ilk = [a.split()[0] for a in asil]
    harita = {}
    for a in asil:
        kisa = a.split()[0] if " " in a and ilk.count(a.split()[0]) == 1 or a.split()[0] in asil else a
        harita[a] = kisa
        harita.setdefault(kisa, kisa)
    return harita


def kisi_duzelt(j, satirlar, bilinen=None):
    """in_frame'de sahnede olmayan adları atar, takma adı asıl ada çevirir; boş ya da eksik
    kadrajları beat'teki konuşanlar (yoksa eylemde adı geçenler) ile doldurur.
    bilinen: bütün senaryonun karakterler() haritası; sahnede adı geçen bilinen kişiler de geçerli."""
    harita = karakterler(satirlar)
    metin = " ".join(satirlar)
    for takma, ad in (bilinen or {}).items():
        if re.search(r"\b" + re.escape(takma) + r"\b", metin, re.I):
            harita.setdefault(takma, ad)
    harita = {k: (bilinen or {}).get(v, v) for k, v in harita.items()}
    rapor = {"atilan": [], "eklenen": 0}
    if not harita:
        return rapor

    def anilanlar(i, k, hepsi=False):
        bulunan = []
        for s in satirlar[i - 1:k]:
            m = re.match(r"^([A-Z][A-Z' .]+?):\s", s)
            if m and m.group(1).strip() in harita:
                bulunan.append(harita[m.group(1).strip()])
        if hepsi or not bulunan:
            for s in satirlar[i - 1:k]:
                for takma, ad in harita.items():
                    if re.search(r"\b" + re.escape(takma) + r"\b", s, re.I):
                        bulunan.append(ad)
        return list(dict.fromkeys(bulunan))

    sahne_kisileri = anilanlar(1, len(satirlar), hepsi=True)
    for b in j["beats"]:
        kisiler = anilanlar(*b["lines"])
        tekli = 0
        for s in b["shots"]:
            eski = s.get("in_frame") or []
            yeni = []
            for ad in eski:
                a = harita.get(str(ad).upper().strip())
                if a:
                    yeni.append(a)
                else:
                    rapor["atilan"].append(ad)
            yeni = list(dict.fromkeys(yeni))
            gecerli_eski = len(yeni)
            cerceve = s.get("shot_framing")
            if cerceve != "Insert" and kisiler:
                if cerceve == "Single" and not yeni:
                    yeni = [kisiler[tekli % len(kisiler)]]
                    tekli += 1
                elif cerceve in ("Two shot", "Over the shoulder") and len(yeni) < 2:
                    yeni = list(dict.fromkeys(yeni + kisiler))[:2]
                elif cerceve == "Group shot" and len(yeni) < len(kisiler):
                    yeni = list(dict.fromkeys(yeni + kisiler))
                elif not yeni:
                    yeni = kisiler[:1]
            # beat'te tek kişi geçiyorsa iki kişilik kadrajın karşı tarafı sahnenin diğer kişisi
            if cerceve in ("Two shot", "Over the shoulder", "Group shot") and len(yeni) < 2:
                yeni = list(dict.fromkeys(yeni + sahne_kisileri))[:2 if cerceve != "Group shot" else None]
            if yeni != eski:
                if len(yeni) > gecerli_eski:
                    rapor["eklenen"] += 1
                s["in_frame"] = yeni
                if isinstance(s.get("people"), int) and s["people"] < len(yeni):
                    s["people"] = len(yeni)
                s["duzeltme"] = (s.get("duzeltme", "") + " kisi").strip()
    return rapor


def uygula(shot_list, fountain):
    shots = shot_list["shots"]
    rapor = {"isik_duzeltilen": isik_duzelt(shots, fountain),
             "eklenen": talimat_ekle(shots, fountain)}
    shot_list["shots"] = [{"shot": i, **{k: v for k, v in s.items() if k != "shot"}}
                          for i, s in enumerate(shots, 1)]
    shot_list["shot_count"] = len(shot_list["shots"])
    return shot_list, rapor
