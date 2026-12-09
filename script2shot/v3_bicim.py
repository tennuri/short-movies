"""v3 biçimi: senaryo satırları numaralanır, model çekimleri satır aralıklarına (beat) bağlar.

Girdi (istem):  [1] INT. KITCHEN - NIGHT
                [2] Anna sits alone...
                [3] TOM: You didn't pick up.
Çıktı:          {"shot_count":N,"beats":[{"lines":[1,2],"shots":[{...}]},{"lines":[3,3],"shots":[...]}]}

Hem eğitim verisi (script2shot screenplay JSON'undan) hem çıkarım (serbest Fountain metninden)
aynı satır biçimini üretir.
"""
import re

ISTEM = "Write the shot list for this scene. Group the shots by the numbered lines they cover."


def istem_yaz(satirlar, n=None):
    bas = ISTEM if n is None else ISTEM[:-1] + f", using {n} shots."
    return bas + "\n\n" + "\n".join(f"[{i}] {s}" for i, s in enumerate(satirlar, 1))


def ad_norm(s):
    """Konuşan adı: parantez, (O.S.)/(V.O.)/CONT'D ve sondaki noktalama atılır."""
    s = re.sub(r"[\(\[\{].*?([\)\]\}]|$)", " ", s)
    s = re.sub(r"\b(CONT'?D|CONTINUED|O\.S\.|V\.O\.|O\.C\.)\b", " ", s, flags=re.I)
    s = re.sub(r"[-.,:;!?\s]+$", "", s.strip())
    return " ".join(s.split())


def tek(s):
    return " ".join(s.split())


def screenplay_satirlari(sahne):
    """script2shot sahne objesi -> (satırlar, {element_index: satır_no})."""
    satirlar, harita, konusan, paren = [], {}, None, ""
    for k, (tag, txt) in enumerate(zip(sahne["tag"], sahne["text"])):
        txt = tek(txt)
        if not txt:
            continue
        if tag == "C":
            konusan, paren = ad_norm(txt), ""
            continue
        if tag == "E" and konusan:
            paren = txt if txt.startswith("(") else f"({txt})"
            continue
        if tag == "D":
            satirlar.append(f"{konusan or '?'}: " + (paren + " " if paren else "") + txt)
            paren = ""
        else:
            satirlar.append(txt)
            if tag in ("S", "N", "T"):
                konusan = None
        harita[k] = len(satirlar)
    return satirlar, harita


def fountain_satirlari(metin):
    """Serbest Fountain metni -> satırlar (diyalog 'AD: metin' biçiminde)."""
    satirlar = []
    for blok in re.split(r"\n\s*\n", metin.strip()):
        L = [tek(l) for l in blok.split("\n") if l.strip()]
        if not L:
            continue
        ad = ad_norm(L[0])
        diyalog = (len(L) > 1 and ad and ad == ad.upper() and re.search(r"[A-Z]", ad)
                   and not re.match(r"^(INT|EXT|I/E)[ .]", ad) and len(ad) < 40)
        if diyalog:
            paren = ""
            for l in L[1:]:
                if l.startswith("("):
                    paren = l
                else:
                    satirlar.append(f"{ad}: " + (paren + " " if paren else "") + l)
                    paren = ""
        elif re.match(r"^(INT|EXT|I/E)[ .]", L[0]):
            satirlar.append(L[0])
            if len(L) > 1:
                satirlar.append(" ".join(L[1:]))
        else:
            satirlar.append(" ".join(L))
    return satirlar


def beatlere_bol(n_satir, cekimler, capalar):
    """cekimler: sıralı shot id listesi; capalar: [(satır_no, {shot id})] eşleşen replikler.
    Her çekime bir hedef satır verir, sonra satırları ardışık beat'lere böler.
    Dönüş: [((ilk, son), [shot id...])]"""
    capalar = sorted((s, min(c), max(c)) for s, c in capalar if c)
    tutarli, son_min = [], -1
    for s, mn, mx in capalar:  # çekim sırasıyla çelişen çapaları at
        if mn >= son_min:
            tutarli.append((s, mn, mx))
            son_min = mn
    hedef, onceki = {}, 1
    for sh in cekimler:
        icinde = [s for s, mn, mx in tutarli if mn <= sh <= mx]
        if icinde:
            t = icinde[0]
        else:
            once = [x for x in tutarli if x[2] < sh]
            sonra = [x for x in tutarli if x[1] > sh]
            if not once:
                ilk = sonra[0][0] if sonra else 1
                t = 1 if ilk > 1 else ilk
            else:
                a = once[-1][0]
                b = sonra[0][0] if sonra else n_satir + 1
                t = a + 1 if b - a > 1 else a
        t = max(t, onceki)
        hedef[sh] = t
        onceki = t
    baslar = sorted(set(hedef.values()))
    beats = []
    for j, b in enumerate(baslar):
        ilk = 1 if j == 0 else b
        son = (baslar[j + 1] - 1) if j + 1 < len(baslar) else n_satir
        beats.append(((ilk, son), [sh for sh in cekimler if hedef[sh] == b]))
    return beats
