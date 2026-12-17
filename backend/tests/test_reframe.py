from app.pipeline import reframe, render
from app.pipeline.reframe import Box


def _cam_frames(n=10, game_faces=True):
    frames = []
    for i in range(n):
        f = [Box(0.08 + 0.001 * (i % 2), 0.32, 0.06, 0.11)]  # streamer: same place every frame
        if game_faces and i % 3 == 0:
            f.append(Box(0.2 + 0.05 * i, 0.3, 0.07, 0.12))  # game character wandering around
        frames.append(f)
    return frames


def test_finds_stationary_facecam_and_ignores_game_faces():
    cam = reframe.find_facecam(_cam_frames())
    assert cam is not None and abs(cam.x - 0.08) < 0.01


def test_no_facecam_when_face_moves_or_is_big():
    moving = [[Box(0.05 + 0.04 * i, 0.3, 0.06, 0.11)] for i in range(10)]
    assert reframe.find_facecam(moving) is None
    big = [[Box(0.1, 0.2, 0.2, 0.35)] for _ in range(10)]
    assert reframe.find_facecam(big) is None


def test_no_facecam_for_two_fixed_faces():
    two = [[Box(0.1, 0.3, 0.05, 0.1), Box(0.85, 0.3, 0.05, 0.1)] for _ in range(10)]
    assert reframe.find_facecam(two) is None


def test_plan_shots_holds_then_cuts():
    frames = [[Box(0.3, 0.2, 0.1, 0.2)]] * 10 + [[Box(0.65, 0.2, 0.1, 0.2)]] * 10
    shots = reframe.plan_shots(frames, fps=2.0, crop_w=0.316)
    assert len(shots) == 2 and shots[0][0] == 0.0 and 4.0 <= shots[1][0] <= 5.5
    assert shots[0][1] < 0.4 < shots[1][1]


def test_track_expr_and_split_geometry():
    expr = render.track_x_expr([(0.0, 0.3), (5.0, 0.7)], 608, 1920)
    assert expr.startswith("if(lt(t,5.00),") and expr.count("if(") == 1
    g = render.split_geometry(Box(0.0, 0.2, 0.2, 0.33), 1920, 1080)
    assert g["top_h"] + g["bot_h"] == 1920
    assert render.SPLIT_TOP_MIN <= g["top_h"] <= render.SPLIT_TOP_MAX
    assert g["gx"] >= 0.2 * 1920 or g["gx"] + g["gw"] <= 0  # screen panel doesn't repeat the cam
    assert all(v % 2 == 0 for v in g.values())


def test_facecam_beside_still_picture_faces():
    # streamer moving a little in their cam + two faces on static cover art that never move
    frames = [[Box(0.07 + 0.01 * (i % 3), 0.31 + 0.01 * (i % 2), 0.06, 0.11),
               Box(0.85, 0.3, 0.05, 0.1), Box(0.75, 0.15, 0.05, 0.1)] for i in range(12)]
    cam = reframe.find_facecam(frames)
    assert cam is not None and cam.x < 0.2
