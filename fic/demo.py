"""Erzeugt eine kleine, rein synthetische Untersuchung für die Bedienübung."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

from fic.imaging import decode_image, encode_png, render_png, view_affine
from fic.store import CaseStore, new_id, now, write_asset

SIZE = (420, 480)
RECT = [218, 170, 335, 244]


def portrait(reference: bool):
    import numpy as np

    background = (215, 229, 235) if reference else (226, 232, 216)
    image = Image.new("RGB", SIZE, background)
    pen = ImageDraw.Draw(image)
    pen.ellipse((42, 365, 378, 562), fill=(40, 72, 87))
    pen.rounded_rectangle((167, 328, 253, 442), radius=25, fill=(197, 137, 106))
    pen.ellipse((87, 169, 129, 267), fill=(199, 144, 116), outline=(111, 77, 61), width=3)
    pen.ellipse((291, 169, 333, 267), fill=(199, 144, 116), outline=(111, 77, 61), width=3)
    pen.ellipse((105, 62, 315, 394), fill=(218, 162, 128), outline=(138, 91, 67), width=4)
    pen.pieslice((96, 46, 324, 221), 180, 355, fill=(66, 54, 56))
    for x in (159, 261):
        shift = 10 if reference and x == 261 else 0
        pen.line((x - 25, 179, x - 8, 174, x + 19, 176 - shift), fill=(81, 58, 54), width=6)
        pen.ellipse((x - 25, 198 - shift, x + 25, 216), fill=(248, 243, 229),
                    outline=(91, 64, 57), width=3)
        pen.ellipse((x - 8, 200 - shift // 2, x + 8, 216 - shift // 2), fill=(49, 78, 78))
    pen.line((207, 222, 191, 281, 211, 291, 230, 281), fill=(151, 93, 70), width=4, joint="curve")
    pen.arc((173, 301, 248, 328), 14, 167, fill=(143, 74, 73), width=5)
    return encode_png(np.asarray(image)[:, :, ::-1])


def assets_and_finding(store, role, reference):
    material_id, frame_id, face_id, region_id, finding_id = (new_id() for _ in range(5))
    source = portrait(reference)
    role_dir = "referenzmaterial" if reference else "spurenmaterial"
    name = "Referenzbild – Zeichnung.png" if reference else "Spurenbild – Zeichnung.png"
    original = write_asset(store.root, f"originale/{material_id}/originaldatei.png",
                           source, "image/png", original_name=name)
    source, metadata = decode_image(store.root / original["path"])
    metadata["description"] = "Synthetische Zeichnung"
    full = write_asset(store.root, f"bilder/{role_dir}/{frame_id}.png", source, "image/png")
    prefix = f"vorbereitung/{role_dir}/{region_id}"
    crop = write_asset(store.root, prefix + "_ausschnitt.png", render_png(source, {}, RECT), "image/png")
    adjustments = {"brightness": 14} if not reference else {}
    adjusted = write_asset(store.root, prefix + "_bearbeitet.png",
                           render_png(source, adjustments, RECT), "image/png")
    transform = list(view_affine(*SIZE, adjustments, RECT))
    region = {
        "id": region_id, "frame_id": frame_id, "face_id": face_id, "region_id": "eye_left",
        "method": "manual", "determination": "confirmed", "rect": RECT, "side_assignment": "left",
        "crop_asset_id": crop["id"], "display_asset_id": adjusted["id"],
        "adjustments": adjustments, "display_transform": transform,
        "annotations": [{"text": "Gezeichnete Lidspalte im markierten Bereich.", "x": RECT[0], "y": RECT[1]}],
    }
    store.batch([
        *[("assets", item) for item in (original, full, crop, adjusted)],
        ("materials", {"id": material_id, "asset_id": original["id"], "name": name,
                       "role": role, "kind": "image"}),
        ("frames", {"id": frame_id, "asset_id": full["id"], "height": SIZE[1], "width": SIZE[0],
                    "material_id": material_id, "metadata": metadata}),
        ("faces", {"id": face_id, "frame_id": frame_id, "method": "manual",
                   "rect": [87, 46, 334, 396]}),
        ("regions", region),
        ("findings", {
            "id": finding_id, "session_id": store.data["active_session_id"], "role": role,
            "region_id": "eye_left", "region_version_id": region_id, "frame_id": frame_id,
            "answers": {"palpebral_fissure": "rising" if reference else "level",
                        "upper_eyelid_margin": "Als dunkle Linie gezeichnet."},
            "visibility": "visible", "assessability": "limited", "status": "reviewed",
            "observations": "Die sichtbare Linie wurde an einer Zeichnung beschrieben.",
            "limitations": "Schematische Darstellung ohne Angaben zu Kamera und Massstab.",
            "view": {"asset_id": adjusted["id"], "adjustments": adjustments, "transform": transform},
            "supporting_frame_ids": [],
        }),
    ], action="create_demo_material")
    return finding_id, frame_id, face_id


def create_demo(root: Path) -> CaseStore:
    store = CaseStore.create(root, "DEMO-001", "Fachperson Demonstration",
                             assignment="Bedienübung mit zwei synthetischen Zeichnungen.",
                             question="Welche unterschiedlichen Einträge zeigt der Demonstrationskatalog?")
    try:
        trace, trace_frame, trace_face = assets_and_finding(store, "trace", False)
        reference, ref_frame, ref_face = assets_and_finding(store, "reference", True)
        store.update_case(settings={"selected_frames": {"trace": trace_frame, "reference": ref_frame},
                                    "selected_faces": {trace_frame: trace_face, ref_frame: ref_face}})
        session = store.data["active_session_id"]
        store.batch([
            ("comparisons", {"id": new_id(), "session_id": session, "region_id": "eye_left",
                             "question_id": "palpebral_fissure", "trace_finding_id": trace,
                             "reference_finding_id": reference, "result": "explained_difference",
                             "explanation": "Die Augenregionen wurden bewusst unterschiedlich gezeichnet."}),
            ("sessions", {**store.data["sessions"][session], "status": "complete", "conclusion": {
                "agreements": "Oberlidrand in beiden Zeichnungen als dunkle Linie sichtbar.",
                "differences": "Unterschiedliche dokumentierte Ausrichtung der Augenwinkel.",
                "limitations": "Die Zeichnungen erlauben nur eine Bedienübung.",
                "text": "Die Ausprägungen unterscheiden sich in der gezeichneten linken Augenregion.",
                "reasoning": "Die Verbindungslinie der beiden Augenwinkel wurde getrennt erfasst.",
                "examiner": store.data["examiner"], "recorded_at": now(),
            }}),
        ], action="complete_demo")
    except BaseException:
        store.close()
        raise
    return store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fallordner", type=Path, help="Ziel für den lokalen Demonstrationsfall")
    parser.add_argument("--paket", type=Path, help="Optionales Ziel für die ZIP-Datei")
    args = parser.parse_args()
    store = create_demo(args.fallordner)
    try:
        if args.paket:
            from fic.reporting import export_package

            export_package(store.root, store.snapshot(), args.paket)
        print(f"Demonstrationsfall erstellt: {store.root}")
    finally:
        store.close()


if __name__ == "__main__":
    main()
