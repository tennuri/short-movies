"""Blender içinde çalışır: blocking + shot listesinden previz kurar ve her planı render eder.

    blender -b --factory-startup -P previz_blender.py -- blocking.json shots.json cikti_klasoru [ornek_sayisi]

Çıktı: cikti_klasoru/<sahne>_<shot>.png ve previz_meta.json (jürinin geometri kontrolleri için:
her karakterin ekran konumu, kadrajda olup olmadığı, başının örtülüp örtülmediği, kamera konumu).
Karakterler basit mankendir (renkli gövde + baş + bakış yönünü gösteren koni burun); ses ve yüz yok.
Render CPU'da (bu makinede GPU bellek yetmiyor; kafe/scripts/render_cpu.py ile aynı).
"""
import json
import math
import sys
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

argv = sys.argv[sys.argv.index("--") + 1:]
BLOCKING = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
SHOTS = {s["shot"]: s for s in json.loads(Path(argv[1]).read_text(encoding="utf-8"))["shots"]}
CIKTI = Path(argv[2])
ORNEK = int(argv[3]) if len(argv) > 3 and not argv[3].startswith("--") else 16
MANKENLI = "--manken" in argv  # derinlikte mankenler varsayılan gizli: kaba manken şekli LTX'e dayatılıp karakteri bozuyordu
DERINLIK = "--derinlik" in argv  # derinlik rehber karelerini render et (LTX Union Control); normal previz karesi yok
CIKTI.mkdir(parents=True, exist_ok=True)

RENKLER = [(0.85, 0.12, 0.10), (0.12, 0.35, 0.90), (0.95, 0.75, 0.05), (0.15, 0.70, 0.30),
           (0.65, 0.25, 0.80), (0.95, 0.45, 0.10)]
RENK_ADLARI = ["kırmızı", "mavi", "sarı", "yeşil", "mor", "turuncu"]

# Plan büyüklüğü -> kadrajın dikey kapsaması (karakter boyuna oran) ve hedef yükseklik (boy oranı)
KADRAJ = {
    "extreme wide shot": (None, 0.50), "wide shot": (1.6, 0.50), "medium wide shot": (1.0, 0.58),
    "medium shot": (0.62, 0.72), "medium close-up": (0.40, 0.84), "close-up": (0.24, 0.91),
    "extreme close-up": (0.13, 0.92), "insert": (None, 0.50), "over-the-shoulder": (0.55, 0.80),
    "point of view": (None, 0.93),
}
ACI = {"eye level": 0, "slight high angle": 15, "high angle": 35, "top-down": 85,
       "slight low angle": -10, "low angle": -25, "floor level": -20}
# Obje türü -> (genişlik, derinlik, yükseklik, renk, şekil)
OBJE = {
    "masa": (1.2, 0.7, 0.75, (0.45, 0.30, 0.18), "kutu"), "sandalye": (0.45, 0.45, 0.9, (0.35, 0.22, 0.12), "kutu"),
    "kapi": (1.0, 0.1, 2.1, (0.30, 0.18, 0.10), "kutu"), "duvar": (3.0, 0.15, 3.0, (0.6, 0.6, 0.58), "kutu"),
    "direk": (0.3, 0.3, 0.8, (0.15, 0.15, 0.15), "silindir"), "kutu": (0.6, 0.6, 0.6, (0.55, 0.45, 0.30), "kutu"),
    "lamba": (0.25, 0.25, 0.45, (0.9, 0.85, 0.6), "lamba"), "tezgah": (2.0, 0.6, 1.0, (0.4, 0.3, 0.25), "kutu"),
    "raf": (1.2, 0.4, 1.8, (0.4, 0.28, 0.16), "kutu"), "korkuluk": (3.0, 0.06, 1.0, (0.3, 0.3, 0.3), "kutu"),
    "arac": (4.2, 1.8, 1.5, (0.3, 0.3, 0.35), "kutu"), "gemi": (24.0, 7.0, 7.0, (0.12, 0.12, 0.14), "kutu"),
    "defter": (0.35, 0.25, 0.04, (0.55, 0.15, 0.10), "kutu"),
}
ZEMIN = {"ahsap": (0.42, 0.30, 0.20), "tas": (0.45, 0.45, 0.43), "beton": (0.55, 0.55, 0.55),
         "hali": (0.40, 0.18, 0.18), "cim": (0.25, 0.45, 0.20), "iskele_su": (0.40, 0.30, 0.22)}


def pusula_vektor(derece: float) -> Vector:
    r = math.radians(derece)
    return Vector((math.sin(r), math.cos(r), 0.0))


def malzeme(ad, rgb, isik=0.0):
    m = bpy.data.materials.new(ad)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*rgb, 1)
    b.inputs["Roughness"].default_value = 0.7
    if isik:
        b.inputs["Emission Color"].default_value = (*rgb, 1)
        b.inputs["Emission Strength"].default_value = isik
    return m


def koleksiyona(obj, koleksiyon):
    for c in obj.users_collection:
        c.objects.unlink(obj)
    koleksiyon.objects.link(obj)


def kutu(ad, w, d, h, mat, konum, rot=0.0, kol=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=(konum[0], konum[1], konum[2] + h / 2))
    o = bpy.context.active_object
    o.name = ad
    o.scale = (w, d, h)
    o.rotation_euler.z = -math.radians(rot)
    o.data.materials.append(mat)
    if kol:
        koleksiyona(o, kol)
    return o


# ---------------------------------------------------------------- sahne
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o, do_unlink=True)
sc = bpy.context.scene
sc.render.engine = "CYCLES"
sc.cycles.device = "CPU"
sc.cycles.samples = ORNEK
sc.cycles.use_denoising = True
sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 540, 960, 100
sc.render.image_settings.file_format = "PNG"
sc.view_settings.view_transform = "Standard"

set_ = BLOCKING["set"]
W, D = set_["genislik_m"], set_["derinlik_m"]
kol_set = bpy.data.collections.new("Set")
sc.collection.children.link(kol_set)
kutu("zemin", W, D, 0.1, malzeme("zemin", ZEMIN[set_["zemin"]]), (0, 0, -0.1), kol=kol_set)
if set_["zemin"] == "iskele_su":
    kutu("su", W * 6, D * 6, 0.05, malzeme("su", (0.05, 0.15, 0.25)), (0, 0, -0.9), kol=kol_set)
if set_["duvarlar"]:
    duvar = malzeme("duvar", (0.62, 0.60, 0.56))
    kutu("duvar_arka", W, 0.15, 3.0, duvar, (0, D / 2, 0), kol=kol_set)
    kutu("duvar_sol", 0.15, D, 3.0, duvar, (-W / 2, 0, 0), kol=kol_set)
    kutu("duvar_sag", 0.15, D, 3.0, duvar, (W / 2, 0, 0), kol=kol_set)

for ob in set_["objeler"]:
    w, d, h, renk, sekil = OBJE[ob["tur"]]
    if ob.get("boyut"):
        w, d, h = ob["boyut"]
    z = ob.get("z", 0.0)
    if sekil == "silindir":
        bpy.ops.mesh.primitive_cylinder_add(radius=w / 2, depth=h, location=(ob["x"], ob["y"], z + h / 2))
        o = bpy.context.active_object
        o.name = ob["id"]
        o.data.materials.append(malzeme(ob["id"], renk))
        koleksiyona(o, kol_set)
    elif sekil == "lamba":
        o = kutu(ob["id"], w, d, h, malzeme(ob["id"], renk, isik=4.0), (ob["x"], ob["y"], z), kol=kol_set)
        bpy.ops.object.light_add(type="POINT", location=(ob["x"], ob["y"], z + h + 0.1))
        bpy.context.active_object.data.energy = 150
    else:
        kutu(ob["id"], w, d, h, malzeme(ob["id"], renk), (ob["x"], ob["y"], z), ob.get("rot_deg", 0), kol=kol_set)

# Işık: previz okunurluk içindir; gece bile mankenler seçilebilmeli.
dunya = bpy.data.worlds.new("dunya")
sc.world = dunya
dunya.use_nodes = True
arka = dunya.node_tree.nodes["Background"]
arka.inputs[0].default_value = {"gunduz": (0.6, 0.7, 0.85, 1), "gece": (0.08, 0.10, 0.18, 1),
                                "ic_mekan_lamba": (0.25, 0.22, 0.18, 1)}[set_["isik"]]
arka.inputs[1].default_value = 1.0
bpy.ops.object.light_add(type="SUN", rotation=(math.radians(50), 0, math.radians(30)))
bpy.context.active_object.data.energy = {"gunduz": 3.0, "gece": 1.2, "ic_mekan_lamba": 1.5}[set_["isik"]]

# ---------------------------------------------------------------- mankenler
kol_k = bpy.data.collections.new("Karakterler")
sc.collection.children.link(kol_k)
mankenler = {}
for i, k in enumerate(BLOCKING["karakterler"]):
    kid, boy = k["karakter_id"], k["boy_m"]
    mat = malzeme(kid, RENKLER[i % len(RENKLER)])
    kok = bpy.data.objects.new(kid, None)
    kol_k.objects.link(kok)
    parcalar = {}

    def parca(ad, nesne):
        nesne.name = f"{kid}_{ad}"
        nesne.data.materials.append(mat)
        nesne.parent = kok
        koleksiyona(nesne, kol_k)
        parcalar[ad] = nesne
        return nesne

    bpy.ops.mesh.primitive_cylinder_add(radius=boy * 0.075, depth=boy * 0.47, location=(0, 0, boy * 0.235))
    parca("bacak", bpy.context.active_object)
    bpy.ops.mesh.primitive_cylinder_add(radius=boy * 0.11, depth=boy * 0.36, location=(0, 0, boy * 0.65))
    parca("govde", bpy.context.active_object)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=boy * 0.075, location=(0, 0, boy * 0.915))
    parca("bas", bpy.context.active_object)
    bpy.ops.mesh.primitive_cone_add(radius1=boy * 0.025, depth=boy * 0.07, location=(0, boy * 0.1, boy * 0.915),
                                    rotation=(-math.radians(90), 0, 0))
    parca("burun", bpy.context.active_object)
    bpy.ops.mesh.primitive_cylinder_add(radius=boy * 0.03, depth=boy * 0.38, location=(boy * 0.12, boy * 0.19, boy * 0.78),
                                        rotation=(-math.radians(90), 0, 0))
    parca("kol", bpy.context.active_object)
    mankenler[kid] = {"kok": kok, "boy": boy, "parcalar": parcalar, "renk": RENK_ADLARI[i % len(RENK_ADLARI)]}


def poz_uygula(kid, yer):
    m = mankenler[kid]
    kok, boy, p = m["kok"], m["boy"], m["parcalar"]
    for o in p.values():
        o.hide_render = o.hide_viewport = False
    kok.location = (yer["x"], yer["y"], 0)
    kok.rotation_euler = (0, 0, -math.radians(yer["bakis_deg"]))
    p["bacak"].rotation_euler = (0, 0, 0)
    p["bacak"].location = (0, 0, boy * 0.235)
    p["kol"].hide_render = p["kol"].hide_viewport = yer["poz"] != "isaret"
    poz = yer["poz"]
    if poz == "oturuyor":
        kok.location.z = -(boy * 0.47 - 0.45)
        p["bacak"].rotation_euler = (math.radians(90), 0, 0)
        p["bacak"].location = (0, boy * 0.2, boy * 0.47 - 0.02)
    elif poz == "yerde":
        kok.rotation_euler = (-math.radians(90), 0, -math.radians(yer["bakis_deg"]))
        kok.location.z = boy * 0.11
    elif poz == "yuruyor":
        kok.rotation_euler.x = math.radians(5)
    return m


def gozlem_noktalari(kid):
    """Baş, göğüs ve ayak noktaları (dünya koordinatı), poz uygulandıktan sonra."""
    bpy.context.view_layer.update()
    p = mankenler[kid]["parcalar"]
    bas = p["bas"].matrix_world.translation.copy()
    govde = p["govde"].matrix_world.translation.copy()
    ayak = p["bacak"].matrix_world @ Vector((0, 0, -mankenler[kid]["boy"] * 0.235))
    return bas, govde, ayak


# ---------------------------------------------------------------- kameralar ve render
kam_veri = bpy.data.cameras.new("kamera")
kam_veri.lens, kam_veri.sensor_fit, kam_veri.sensor_height = 35, "VERTICAL", 24
kam = bpy.data.objects.new("kamera", kam_veri)
sc.collection.objects.link(kam)
sc.camera = kam
vfov = 2 * math.atan(kam_veri.sensor_height / 2 / kam_veri.lens)

obje_merkez = {}
for ob in set_["objeler"]:
    w, d, h, *_ = OBJE[ob["tur"]]
    if ob.get("boyut"):
        w, d, h = ob["boyut"]
    obje_merkez[ob["id"]] = (Vector((ob["x"], ob["y"], ob.get("z", 0.0) + h / 2)), max(w, d, h))

def derinlik_kur():
    """Derinlik: her mesh'e 'View Z Depth' -> 1/z -> sabit aralık (0,4-40 m) -> karekök -> beyaz Emission malzemesi (yakın
    parlak). Compositor kullanılmaz (Blender 5'te Scene.node_tree yok); HATE sahne_kur.py ile aynı yöntem, 4 ve 5'te çalışır."""
    sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = 640, 1152, 100
    sc.cycles.samples, sc.cycles.use_denoising = 4, False
    sc.render.image_settings.file_format, sc.render.image_settings.color_mode = "PNG", "BW"
    sc.view_settings.view_transform = "Standard"
    m = bpy.data.materials.new("derinlik")
    m.use_nodes = True
    n, l = m.node_tree.nodes, m.node_tree.links
    n.clear()
    kam_d = n.new("ShaderNodeCameraData")
    bol = n.new("ShaderNodeMath")
    bol.operation = "DIVIDE"
    bol.inputs[0].default_value = 1.0
    harita = n.new("ShaderNodeMapRange")
    harita.clamp = True
    # Aralık sete göre: ahır gibi 5-8 m'lik iç mekânda 0,4-40 m her şeyi beyaza çekiyordu (Kaşağı S01 denemesi)
    uzak = max(10.0, 1.5 * math.hypot(W, D))
    harita.name = "derinlik_harita"
    harita.inputs["From Min"].default_value, harita.inputs["From Max"].default_value = 1 / uzak, 1 / 0.3
    harita.inputs["To Min"].default_value, harita.inputs["To Max"].default_value = 0.0, 1.0
    kok = n.new("ShaderNodeMath")
    kok.operation = "POWER"
    kok.inputs[1].default_value = 0.5
    em = n.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (1, 1, 1, 1)
    cikis = n.new("ShaderNodeOutputMaterial")
    l.new(kam_d.outputs["View Z Depth"], bol.inputs[1])
    l.new(bol.outputs["Value"], harita.inputs["Value"])
    l.new(harita.outputs["Result"], kok.inputs[0])
    l.new(kok.outputs["Value"], em.inputs["Strength"])
    l.new(em.outputs["Emission"], cikis.inputs["Surface"])
    kutu("tavan_derinlik", W, D, 0.15, malzeme("tavan_derinlik", (0.6, 0.6, 0.6)), (0, 0, 3.0), kol=kol_set) \
        if set_["duvarlar"] else None  # iç mekân: tavan yoksa yukarı bakan plan siyah (uzak sınırın ötesi) çıkıyordu
    if not set_["duvarlar"]:  # duvarsız set (blocking 'duvarlar': false) derinlikte boşluk/gradyan veriyordu: arka ve yan duvar eklenir
        duvar = malzeme("duvar_derinlik", (0.6, 0.6, 0.6))
        kutu("duvar_arka", W, 0.15, 3.0, duvar, (0, D / 2, 0), kol=kol_set)
        kutu("duvar_sol", 0.15, D, 3.0, duvar, (-W / 2, 0, 0), kol=kol_set)
        kutu("duvar_sag", 0.15, D, 3.0, duvar, (W / 2, 0, 0), kol=kol_set)
    for o in bpy.data.objects:
        if o.type == "MESH":
            o.data.materials.clear()
            o.data.materials.append(m)
    sc.world.node_tree.nodes["Background"].inputs[1].default_value = 0.0  # arka plan siyah
    for o in bpy.data.objects:
        if o.type == "LIGHT":
            o.hide_render = True


def derinlik_render(b, sh, kam):
    """Planın başlangıç kamerasından, movement alanına göre kamera yoluyla RENDER_FPS karelik derinlik dizisi."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import derinlik as dr

    # Kamera set içinde kalsın (geniş planda duvarın dışına düşüp tek bir yüzey görüyordu), duvardan en az 0,6 m.
    # Bakış noktası planın kendi hedefi kalır (göğüse değil: orta yakın planda gövde tüm kareyi dolduruyordu).
    hedef_p = hedef_noktasi(b, sh)
    if not MANKENLI:  # poz_uygula parçaları yeniden görünür yaptığı için gizleme render'dan hemen önce
        for m in mankenler.values():
            for o in m["parcalar"].values():
                o.hide_render = True
    ileri = kam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    bakis = kam.location + ileri * (hedef_p - kam.location).length
    kam.location.x = max(-W / 2 + 0.6, min(W / 2 - 0.6, kam.location.x))
    kam.location.y = max(-D / 2 + 0.6, min(D / 2 - 0.6, kam.location.y))
    kam.location.z = max(0.25, min(2.6, kam.location.z))
    # Yakın planlarda kamera özneye çok yaklaşıp gövdenin içine girmesin (kare tek tonlu beyaz oluyordu).
    alt = {"extreme close-up": 0.7, "close-up": 0.9, "insert": 0.7, "over-the-shoulder": 1.1,
           "medium close-up": 1.3, "medium shot": 1.8}.get(sh["size"], 0)
    gerek = (bakis - kam.location).normalized()
    uzaklik = (hedef_p - kam.location).length
    if uzaklik < alt:
        kam.location = kam.location - gerek * (alt - uzaklik)
        kam.location.x = max(-W / 2 + 0.6, min(W / 2 - 0.6, kam.location.x))
        kam.location.y = max(-D / 2 + 0.6, min(D / 2 - 0.6, kam.location.y))
    # Kamera bir duvarın içindeyse ya da özneyle arasında duvar varsa (bloklama kamerayı odanın dışına koyabiliyor),
    # özne çevresinde döndürüp ilk serbest konumu seç. ray_cast iki yüzü de vurur: duvar içinden atılan ışın hemen çarpar.
    def _kisit(v):
        return Vector((max(-W / 2 + 0.6, min(W / 2 - 0.6, v.x)), max(-D / 2 + 0.6, min(D / 2 - 0.6, v.y)), v.z))

    def _serbest(konum):
        yon_h = hedef_p - konum
        if yon_h.length < 0.3:
            return False
        isabet, _, _, _, nesne, _ = bpy.context.scene.ray_cast(bpy.context.view_layer.depsgraph, konum,
                                                              yon_h.normalized(), distance=yon_h.length - 0.25)
        if not isabet or not nesne:
            return True
        return any(nesne.name.startswith(k + "_") for k in mankenler) or nesne.name == b["ozne"]

    if not _serbest(kam.location):
        alt_r = max(alt, 1.2)
        d0 = kam.location - hedef_p
        d0.z = 0
        if d0.length < 1e-3:
            d0 = Vector((0, -1, 0))
        z_ay = max(hedef_p.z + 0.2, 0.5) if sh["size"] not in ("wide shot", "extreme wide shot") else kam.location.z
        bulundu = False
        for r in (alt_r * 1.1, alt_r * 1.7, alt_r * 2.5):
            for aci in (0, 90, -90, 180, 45, -45, 135, -135):
                dd = Matrix.Rotation(math.radians(aci), 3, "Z") @ d0.normalized()
                aday = _kisit(Vector((hedef_p.x, hedef_p.y, z_ay)) + dd * r)
                if (aday - hedef_p).length >= alt_r * 0.9 and _serbest(aday):
                    kam.location = aday
                    bakis = hedef_p
                    bulundu = True
                    break
            if bulundu:
                break
        print(f"DERINLIK_KAMERA shot {b['shot']}: duvar/engel nedeniyle kamera taşındı, bulundu={bulundu}")
    kam.data.lens = 20 if sh["size"] in ("extreme wide shot", "wide shot") else 35  # geniş planda daha geniş açı
    kam.rotation_euler = (bakis - kam.location).to_track_quat("-Z", "Y").to_euler()
    bpy.context.view_layer.update()
    uzak = max(4.0, min(max(10.0, 1.5 * math.hypot(W, D)), (hedef_p - kam.location).length + 5.0))
    for dugum in bpy.data.materials["derinlik"].node_tree.nodes:  # uzak sınır özneden birkaç metre ötede: figür beyaza kaçmaz
        if dugum.bl_idname == "ShaderNodeMapRange":
            dugum.inputs["From Min"].default_value = 1 / uzak
    konum0 = (kam.location.x, kam.location.y, kam.location.z)
    yon = kam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    mesafe = max((hedef_noktasi(b, sh) - kam.location).length, 0.5)
    hedef0 = (konum0[0] + yon.x * mesafe, konum0[1] + yon.y * mesafe, konum0[2] + yon.z * mesafe)
    n = dr.plan_kare_sayisi(float(sh["duration_s"]))
    klasor = CIKTI / "derinlik" / f"{BLOCKING['sahne_id']}_{b['shot']:02d}"
    klasor.mkdir(parents=True, exist_ok=True)
    for i, (k, h) in enumerate(dr.kamera_yolu(sh["movement"], konum0, hedef0, n)):
        kam.location = Vector(k)
        kam.rotation_euler = (Vector(h) - kam.location).to_track_quat("-Z", "Y").to_euler()
        bpy.context.view_layer.update()
        sc.render.filepath = str(klasor / f"{i + 1:04d}.png")
        bpy.ops.render.render(write_still=True)


def hedef_noktasi(b, sh):
    if b["ozne"] in mankenler:
        _, govde, _ = gozlem_noktalari(b["ozne"])
        return govde
    return obje_merkez[b["ozne"]][0]


if DERINLIK:
    derinlik_kur()

meta = {"sahne_id": BLOCKING["sahne_id"], "renkler": {k: m["renk"] for k, m in mankenler.items()}, "shots": []}
for b in BLOCKING["shots"]:
    sh = SHOTS.get(b["shot"])
    if not sh:
        continue
    gorunen = {y["karakter_id"] for y in b["yerlesim"]}
    for kid, m in mankenler.items():
        for o in m["parcalar"].values():
            # hide_viewport da gerekli: ray_cast render gizliliğine bakmaz, gizli manken başı "örter".
            o.hide_render = o.hide_viewport = kid not in gorunen or (DERINLIK and not MANKENLI)
    for y in b["yerlesim"]:
        poz_uygula(y["karakter_id"], y)
    bpy.context.view_layer.update()

    oran, hedef_oran = KADRAJ.get(sh["size"], (0.62, 0.72))
    if b["ozne"] in mankenler:
        bas, govde, ayak = gozlem_noktalari(b["ozne"])
        boy = mankenler[b["ozne"]]["boy"]
        yatik = next(y for y in b["yerlesim"] if y["karakter_id"] == b["ozne"])["poz"] == "yerde"
        hedef = govde if yatik else ayak + Vector((0, 0, boy * hedef_oran))
        kapsama = (2.5 if yatik else boy * (oran or 1.6)) if sh["size"] != "extreme wide shot" else max(W, D) * 0.8
    else:
        hedef, olcu = obje_merkez[b["ozne"]]
        kapsama = olcu * (1.6 if sh["size"] == "insert" else 3.0)
    mesafe = (kapsama / 2) / math.tan(vfov / 2)
    egim = math.radians(ACI.get(sh["angle"], 0))
    yon = pusula_vektor(b["kamera_yonu_deg"])

    if sh["size"] == "over-the-shoulder" and b.get("omuz_karakter") in mankenler:
        obas, _, _ = gozlem_noktalari(b["omuz_karakter"])
        geri = (obas - hedef).normalized()
        geri.z = 0
        sag = Vector((geri.y, -geri.x, 0)).normalized()
        konum = obas + geri.normalized() * 0.55 + sag * 0.3 + Vector((0, 0, 0.05))
    elif sh["size"] == "point of view" and b["ozne"] in mankenler:
        bas, _, _ = gozlem_noktalari(b["ozne"])
        bakis = next(y for y in b["yerlesim"] if y["karakter_id"] == b["ozne"])["bakis_deg"]
        konum = bas + pusula_vektor(bakis) * 0.12
        hedef = bas + pusula_vektor(bakis) * 3 + Vector((0, 0, -0.4))
    elif sh["angle"] == "floor level":
        konum = hedef + yon * mesafe
        konum.z = 0.25
    else:
        konum = hedef + yon * (mesafe * math.cos(egim)) + Vector((0, 0, mesafe * math.sin(egim)))
    kam.location = konum
    kam.rotation_euler = (hedef - konum).to_track_quat("-Z", "Y").to_euler()
    kam.rotation_euler.y += math.radians(2.5) if sh["movement"] == "handheld" else 0
    bpy.context.view_layer.update()

    kayit = {"shot": b["shot"], "size": sh["size"], "angle": sh["angle"], "kamera": list(kam.location),
             "kamera_yonu_deg": b["kamera_yonu_deg"], "karakterler": {}}
    for y in b["yerlesim"]:
        kid = y["karakter_id"]
        bas, govde, ayak = gozlem_noktalari(kid)
        ekran = {ad: list(world_to_camera_view(sc, kam, nokta)) for ad, nokta in
                 (("bas", bas), ("govde", govde), ("ayak", ayak))}
        # Baş örtülü mü: kameradan başa ışın; önce başka bir nesneye çarparsa örtülü.
        yon_bas = bas - kam.location
        isabet, _, _, _, nesne, _ = sc.ray_cast(bpy.context.view_layer.depsgraph, kam.location,
                                                yon_bas.normalized(), distance=yon_bas.length - 0.12)
        ortuen = nesne.name if isabet and nesne and not nesne.name.startswith(kid + "_") else None
        kayit["karakterler"][kid] = {"x": y["x"], "y": y["y"], "poz": y["poz"], "ekran": ekran, "bas_ortulu": ortuen}
    if DERINLIK:
        derinlik_render(b, sh, kam)
        kayit["derinlik"] = str(CIKTI / "derinlik" / f"{BLOCKING['sahne_id']}_{b['shot']:02d}")
    else:
        sc.render.filepath = str(CIKTI / f"{BLOCKING['sahne_id']}_{b['shot']:02d}.png")
        bpy.ops.render.render(write_still=True)
        kayit["render"] = sc.render.filepath
    meta["shots"].append(kayit)
    print(f"PREVIZ_SHOT {b['shot']} tamam")

(CIKTI / "previz_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
print("PREVIZ_BITTI")
