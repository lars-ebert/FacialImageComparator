from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
import multiprocessing
import struct

import av
import numpy as np
from PIL import Image
import pytest

from fic.imaging import (
    decode_image, encode_png, orient_pixels, orientation_affine, polygon_mask, read_pixels, render_png, view_affine,
)
from fic.inference import analyse, locate
from fic.video import decode, probe


@pytest.mark.parametrize("orientation", range(1, 9))
def test_pixel_edge_and_exif_mappings(tmp_path, orientation):
    base = np.arange(1, 7, dtype=np.uint8).reshape(2, 3)
    source = tmp_path / "Frühe Aufnahme.png"
    exif = Image.Exif()
    exif[274] = orientation
    Image.fromarray(base).save(source, exif=exif)
    png, metadata = decode_image(source)
    actual = read_pixels(png)
    assert np.array_equal(actual, orient_pixels(base, orientation))
    affine = np.array(orientation_affine(orientation, 3, 2)).reshape((2, 3))
    assert metadata["source_to_base"] == list(affine.flat)
    for y, x in np.ndindex(base.shape):
        output_x, output_y = affine @ [x + 0.5, y + 0.5, 1]
        assert actual[int(output_y), int(output_x)] == base[y, x]


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_oriented_tiff(tmp_path, dtype):
    base = np.arange(1, 7, dtype=dtype).reshape(2, 3)
    source = tmp_path / "Frühe Aufnahme.tiff"
    exif = Image.Exif()
    exif[274] = 6
    Image.fromarray(base).save(source, exif=exif)
    png, metadata = decode_image(source)
    assert metadata["source_to_base"] == [0, -1, 2, 1, 0, 0]
    assert np.array_equal(read_pixels(png), np.rot90(base, -1))


def test_capture_time_preserves_unknown_offset(tmp_path):
    source = tmp_path / "Aufnahme.png"
    exif = Image.Exif()
    exif[36867] = "2025:02:03 04:05:06"
    Image.new("RGB", (5, 5)).save(source, exif=exif)
    _, metadata = decode_image(source)
    assert metadata["source_capture_time_raw"] == "2025:02:03 04:05:06"
    assert metadata["source_capture_time"] == "2025-02-03T04:05:06"
    assert metadata["source_capture_offset_raw"] is None


def test_sixteen_bit_colour_crop_and_affine(tmp_path):
    base = np.arange(5 * 7 * 3, dtype=np.uint16).reshape(5, 7, 3) * 401
    source = tmp_path / "Farbwerte.png"
    original = encode_png(base)
    source.write_bytes(original)
    png, metadata = decode_image(source)
    assert metadata["source_bits"] == [16]
    assert metadata["bit_depth"] == 16
    assert np.array_equal(read_pixels(png), base)
    rect = (2, 1, 6, 4)
    options = {"rotation": 90, "mirror": True}
    rendered = read_pixels(render_png(png, options, rect))
    assert rendered.dtype == np.uint16
    affine = np.array(view_affine(7, 5, options, rect)).reshape((2, 3))
    assert rendered.shape == (4, 3, 3)
    for y in range(1, 4):
        for x in range(2, 6):
            output_x, output_y = affine @ [x + 0.5, y + 0.5, 1]
            assert np.array_equal(rendered[int(output_y), int(output_x)], base[y, x])
    assert source.read_bytes() == original


def test_polygons_and_mask_rotation_are_categorical():
    png = polygon_mask(25, 20, [(4, 4), (22, 7), (7, 17)])
    mask = read_pixels(png)
    assert mask[8, 9] == 1 and mask[1, 18] == 0
    rotated = read_pixels(render_png(png, {"rotation": 16, "brightness": 50}, categorical=True))
    assert set(np.unique(rotated)) == {0, 1}


def test_missing_models_leave_manual_face_and_region_available(tmp_path):
    image = tmp_path / "Zeichnung.png"
    image.write_bytes(encode_png(np.zeros((50, 70, 3), np.uint8)))
    located = locate(image, tmp_path)
    assert located["faces"] == [] and "Modelldatei fehlt" in located["errors"][0]
    manual = analyse(image, (9, 10, 51, 42), tmp_path)
    assert len(manual["errors"]) == 2
    assert manual["regions"] == [{
        "region_id": "overall", "rect": [9, 10, 51, 42], "method": "face_rectangle",
        "side_assignment": "bilateral",
    }]


def test_native_decoder_uses_portable_spawn(tmp_path):
    source = tmp_path / "Quelle für Arbeitsprozess.png"
    Image.new("RGB", (30, 20)).save(source)
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as native:
        decoded, metadata = native.submit(decode_image, source).result(timeout=20)
    assert read_pixels(decoded).shape[:2] == (20, 30)
    assert (metadata["width"], metadata["height"]) == (30, 20)


def test_variable_frame_positions_and_navigation(tmp_path):
    source = tmp_path / "Zeitpositionen.mp4"
    timestamps = [0, 42, 103, 128, 222, 360]
    with av.open(str(source), "w") as container:
        stream = container.add_stream("libx264", rate=25)
        stream.width, stream.height, stream.pix_fmt = 96, 64, "yuv420p"
        stream.codec_context.time_base = Fraction(1, 1000)
        stream.options = {"g": "2", "bf": "0"}
        for index, timestamp in enumerate(timestamps):
            rgb = np.full((64, 96, 3), index * 32, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = timestamp, Fraction(1, 1000)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    metadata = probe(source)
    assert metadata["streams"][0]["width"] == 96
    raster, selected = decode(source, seconds=0.110)
    assert selected["seconds"] == 0.103
    assert read_pixels(raster).shape == (64, 96, 3)
    assert selected["decoder"]["pyav"] == av.__version__
    _, next_frame = decode(source, pts=selected["stream_pts"], direction=1)
    assert next_frame["seconds"] == 0.128
    _, previous = decode(source, pts=selected["stream_pts"], direction=-1)
    assert previous["seconds"] == 0.042
    assert decode(source, pts=selected["stream_pts"])[0] == raster

    # Write the known 90-degree track display matrix into the synthetic
    # container. An independently decoded original frame is the oracle.
    contents = bytearray(source.read_bytes())
    track_header = contents.index(b"tkhd") + 4
    assert contents[track_header] == 0
    struct.pack_into(">9i", contents, track_header + 40, 0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824)
    oriented = tmp_path / "Gedreht.mp4"
    oriented.write_bytes(contents)
    rotated, frame = decode(oriented, pts=selected["stream_pts"])
    assert abs(frame["video_rotation_ccw"]) == 90
    assert frame["display_matrix"]
    assert read_pixels(rotated).shape == (96, 64, 3)
    expected = np.rot90(read_pixels(raster), 1 if frame["video_rotation_ccw"] == 90 else -1)
    assert np.array_equal(read_pixels(rotated), expected)
