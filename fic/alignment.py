"""Anzeige-Bezugspunkte in Koordinaten des orientierten Basisbildes."""

from math import atan2, degrees, dist, isfinite


def eye_angle(points):
    eyes = points.get("eyes") or []
    if len(eyes) != 2 or not all(isfinite(value) for point in eyes for value in point):
        return None
    left, right = sorted(eyes)
    if dist(left, right) < 3 or right[0] - left[0] < 1:
        return None
    return -degrees(atan2(right[1] - left[1], right[0] - left[0]))


def model_points(landmarks, detector, width, height):
    if len(landmarks or []) == 478:
        centre = lambda a, b: [(p + q) / 2 for p, q in zip(landmarks[a], landmarks[b])]
        result = {"eyes": [centre(33, 133), centre(362, 263)], "chin": landmarks[152], "method": "MediaPipe"}
    else:
        result = {"eyes": (detector or [])[:2], "method": "YuNet"}
    if not all(0 <= x <= width and 0 <= y <= height for x, y in result["eyes"]) or eye_angle(result) is None:
        return {}
    chin = result.get("chin")
    if chin and not (0 <= chin[0] <= width and 0 <= chin[1] <= height):
        result.pop("chin")
    return result


def common_reference(first, second):
    pair = (first or {}, second or {})
    if any(eye_angle(points) is None for points in pair):
        return None
    centres = [[(a + b) / 2 for a, b in zip(*points["eyes"])] for points in pair]
    use_chin = all(p.get("chin") and dist(c, p["chin"]) > 3 for p, c in zip(pair, centres))
    lengths = [dist(c, p["chin"]) if use_chin else dist(*p["eyes"]) for p, c in zip(pair, centres)]
    return ("chin" if use_chin else "eyes"), tuple(zip(centres, lengths))


def documented_reference(snapshot):
    settings = snapshot["settings"]
    roles = ("trace", "reference")
    frame_ids = [settings.get("selected_frames", {}).get(role) for role in roles]
    face_ids = [settings.get("selected_faces", {}).get(frame) for frame in frame_ids]
    points = [(snapshot["faces"].get(face) or {}).get("alignment") for face in face_ids]
    selected = common_reference(*points)
    if selected is None:
        return {"method": "relative"}
    method, references = selected
    return {"method": method, "roles": {
        role: {"frame_id": frame, "face_id": face, "points": alignment, "center": center, "length": length,
               "base_to_normalized": [1 / length, 0, -center[0] / length, 0, 1 / length, -center[1] / length]}
        for role, frame, face, alignment, (center, length) in zip(roles, frame_ids, face_ids, points, references)
    }}
