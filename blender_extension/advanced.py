"""Optional teaching rules. These are deliberately separated from FDS probe readings."""

from math import inf
import bpy
from mathutils import Vector
from . import designer, dynamics

originals = {}


def automatic(o):
    m = o.evacplan_marker
    return m.opening == "DOOR" and m.auto_door and not m.is_open


def structures(context, points, air, unit):
    gates = {}
    doors = {}
    slabs = {}
    for o in context.visible_objects:
        m = o.evacplan_marker
        if o.type != "MESH" or not (automatic(o) or m.collapse_after > 0):
            continue
        box = designer.bounds(o)
        if automatic(o):
            direction = min((0, 1), key=lambda a: box[a][1] - box[a][0])
            axis = 1 - direction
            mid = sum(box[direction]) / 2
            edges = set()
            for a, items in air.items():
                p = points[a]
                if not box[2][0] <= p.z + 1 / unit <= box[2][1]:
                    continue
                if abs(p[direction] - mid) * unit > 1:
                    continue
                for b in items:
                    q = points[b]
                    if (p[direction] < mid) == (q[direction] < mid):
                        continue
                    y = (p[axis] + q[axis]) / 2
                    if box[axis][0] - 0.05 / unit <= y <= box[axis][1] + 0.05 / unit:
                        edges.add((a, b))
                        gates[a, b] = inf
            doors[o.name] = (edges, box, direction)
        elif m.collapse_after:
            cells = {
                k
                for k, p in points.items()
                if box[0][0] <= p.x <= box[0][1]
                and box[1][0] <= p.y <= box[1][1]
                and 0.4 < (box[2][0] - p.z) * unit < 4.2
            }
            if cells:
                z = max(points[k].z for k in cells)
                slabs[o.name] = (
                    m.collapse_after,
                    {k for k in cells if abs(points[k].z - z) * unit < 0.12},
                    z - box[2][0],
                )
    return gates, doors, slabs


def open_near(hist, doors, gates, p, q, now, unit):
    changed = False
    for name, (edges, box, a) in doors.items():
        if name in hist.opened:
            continue
        middle = sum(box[a]) / 2
        if not box[2][0] <= p.z + 1 / unit <= box[2][1]:
            continue
        if (
            abs(q[a] - middle) * unit > 0.52
            or not box[1 - a][0] - 0.1 / unit <= q[1 - a] <= box[1 - a][1] + 0.1 / unit
        ):
            continue
        if abs(p[a] - middle) < abs(q[a] - middle) and abs(p[a] - middle) * unit > 0.05:
            continue
        hist.opened[name] = now
        for edge in edges:
            gates[edge] = now
        changed = True
    return changed


def collapse(hist, slabs, now, closed):
    changed = False
    for name, (delay, cells, delta) in slabs.items():
        if name in hist.fallen:
            continue
        when = min(
            (
                hist.fire[k] + delay
                for k in cells
                if k in hist.fire and hist.fire[k] + delay < hist.cleared.get(k, inf)
            ),
            default=inf,
        )
        if now >= when:
            hist.fallen[name] = (when, delta)
            hist.debris.update(cells)
            for k in cells:
                hist.debris_time[k] = min(when, hist.debris_time.get(k, inf))
            closed.update(cells)
            changed = True
    return changed


def crowd(s, states, traffic, index, now, unit, history, base):
    pos = traffic.positions[s.node]
    count = 0
    for i, (p, v, t0, t1) in traffic.active.items():
        if i != index and t1 > now and (pos - p - v * (now - t0)).length < 0.85:
            count += 1
    dt = max(0.0, now - s.checked)
    s.checked = now
    s.pressure += dt * max(0, count - 3)
    if s.pressure >= 4:
        history.injuries.setdefault(s.actor, now - base)
    s.load = min(0.65, 0.08 * count)
    # Prefer the last few traversed cells of nearby members of the same group.
    history.follow = set()
    if s.team or s.stress > 0.5:
        for i, other in enumerate(states):
            if i == index or other.destination or not other.path:
                continue
            if (other.path[-1] * unit - pos).length > 3:
                continue
            if (s.team and other.team == s.team) or s.stress > 0.5:
                history.follow.update(history.lookup.get(tuple(v)) for v in other.path[-5:])


def health(hist, routes, base, duration, cfg):
    from .breathing import Exposure

    if not cfg.extended:
        return
    for path, costs, v, delay, _, name, dest, _ in routes:
        track = hist.breathing.get(name)
        if not track or track.down is None:
            continue
        # A separate, optional scenario endpoint for sustained exposure after collapse.
        more = Exposure(hist, track.last, base, cfg)
        more.limit = track.limit * cfg.fatal_factor
        more.times = [track.down]
        more.values = [track.limit]
        for i, p in enumerate(path):
            if delay + costs[i] / v > more.times[-1]:
                more.advance(hist.lookup.get(tuple(p), more.last), base + delay + costs[i] / v)
        if not dest:
            more.advance(more.last, base + duration)
        if more.down is not None:
            hist.fatal[name] = more.down


def restore(key):
    for o, matrix, color in originals.pop(key, {}).values():
        try:
            o.matrix_basis = matrix
            o.color = color
        except ReferenceError:
            pass


def animate(key, t):
    from . import _building_fires, _walkthroughs, _walking_objects, route_pose

    if key not in _building_fires:
        return
    (hist, pts, u), base = _building_fires[key]
    scene = next((s for s in bpy.data.scenes if s.as_pointer() == key), None)
    if not scene:
        return
    cfg = scene.evacplan_simulation
    cache = originals.setdefault(key, {})

    def remember(o):
        if o.name not in cache:
            cache[o.name] = (o, o.matrix_basis.copy(), tuple(o.color))
        return cache[o.name][1]

    glass=hist.flow.glass
    for cell,when in glass.broken.items():
        o=scene.objects.get(glass.panes[cell][0])
        if o and o.mode=="OBJECT":
            original=remember(o)
            if t+base>=when:
                o.scale=(0.,0.,0.)
            else:
                o.matrix_basis=original
    for name, when in hist.opened.items():
        o = scene.objects.get(name)
        if o:
            m = remember(o).copy()
            a = max(range(2), key=lambda i: o.dimensions[i])
            m.translation += (
                m.to_quaternion()
                @ Vector((int(a == 0), int(a == 1), 0))
                * o.dimensions[a]
                * max(0, min(1, (t + base - when) * 2))
            )
            o.matrix_basis = m
    for name, (when, delta) in hist.fallen.items():
        o = scene.objects.get(name)
        if o:
            m = remember(o).copy()
            m.translation.z += delta * max(0, min(1, (t + base - when) * 2)) ** 2
            o.matrix_basis = m
    if cfg.color_people:
        for name, (o, _, _) in _walking_objects.get(key, {}).items():
            if o.evacplan_marker.kind != "PERSON":
                continue
            remember(o)
            o.color = status(hist, name, t)
    from . import playback

    if cfg.auto_slice and key in playback.views and bpy.context.scene==scene:
        r = playback.select_route(scene, _walkthroughs[key])
        height = route_pose(r, t)[0].z
        z = min(hist.levels, key=lambda level: abs(level - height))
        if not cfg.slice_enabled or abs(cfg.slice_z - z * u) > 0.1:
            cfg.slice_z = z * u
            bpy.ops.evacplan.observe(mode="FLOOR")


def status(hist, name, t):
    if hist.fatal.get(name, inf) <= t:
        return (0.08, 0.08, 0.08, 1)
    track = hist.breathing.get(name)
    if any(j.person == name and j.delivered and t >= j.end for j in hist.carries):
        return (0.08, 0.94, 0.46, 1)
    if track and track.down is not None and t >= track.down:
        return (1, 0.04, 0.12, 1)
    if any(j.helper == name and j.start <= t < j.end for j in hist.carries):
        return (0.08, 0.94, 0.46, 1)
    if hist.injuries.get(name, inf) <= t:
        return (1, 0.22, 0.02, 1)
    if track and track.sample(t)[0]:
        return (1, 0.65, 0.03, 1)
    return (0.07, 0.44, 0.98, 1)


class Probe(bpy.types.Operator):
    bl_idname = "evacplan.probe"
    bl_label = "Замеры под курсором"

    def invoke(self, context, event):
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        from bpy_extras.view3d_utils import region_2d_to_origin_3d, region_2d_to_vector_3d
        from . import _building_fires, preview_elapsed

        area = context.area
        key = context.scene.as_pointer()
        if event.type in {"ESC", "RIGHTMOUSE", "LEFTMOUSE"} or key not in _building_fires:
            area.header_text_set(None)
            return {"FINISHED"}
        if event.type == "MOUSEMOVE":
            reg = next(r for r in area.regions if r.type == "WINDOW")
            xy = (event.mouse_x - reg.x, event.mouse_y - reg.y)
            rv = area.spaces.active.region_3d
            p = region_2d_to_origin_3d(reg, rv, xy)
            d = region_2d_to_vector_3d(reg, rv, xy)
            (hist, pts, u), base = _building_fires[key]
            t = base + preview_elapsed(key)
            z = context.scene.evacplan_simulation.slice_z / u
            if abs(d.z) < 0.00001:
                return {"PASS_THROUGH"}
            q = p + d * ((z - p.z) / d.z)
            k = min(pts, key=lambda n: (pts[n] - q).length_squared)
            msg = ["Esc · выход", f"Z {z * u:.1f} м"]
            if (pts[k] - q).length * u > 0.75:
                msg.append("Вне сетки")
            else:
                field = hist.measurements
                i = field.index(t) if field else -1
                if field and k in field.owners and i >= 0:
                    msg.append(f"FDS {field.times[i]:.1f} с")
                    for gas, col in field.columns[field.owners[k]].items():
                        label = {
                            "VISIBILITY": "Видимость, м",
                            "TEMPERATURE": "T, °C",
                            "FED": "FED",
                        }.get(gas, gas + " кг/м³")
                        msg.append(f"{label} {field.samples[i][col]:.3g}")
                else:
                    msg.append("Нет замеров FDS")
                    msg.extend(
                        f"{h} м · дым {dynamics.obscurity(hist, k, t, h):.0%}"
                        for h in (0.4, 1.0, 1.6)
                    )
            area.header_text_set("   |   ".join(msg))
        return {"PASS_THROUGH"}
