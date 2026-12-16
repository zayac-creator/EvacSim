"""Temporary geometry, camera and timeline for a running preview."""

from math import sin, cos, tau, atan2
from time import monotonic
from bisect import bisect_right
from functools import cache

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import dynamics, review, breathing

rigs, views, hidden, rates = {}, {}, {}, {}


def set_rate(cfg, context):
    from . import _walkthroughs, preview_elapsed

    key = cfg.id_data.as_pointer()
    if key in _walkthroughs:
        t = preview_elapsed(key)
        rates[key] = int(cfg.play_rate)
        _walkthroughs[key] = (monotonic() - t / rates[key], *_walkthroughs[key][1:])


def select_route(scene, preview):
    if bpy.context.scene == scene and bpy.context.active_object:
        selected = bpy.context.active_object.name
        route = next((r for r in preview[1] if r[-3] == selected), None)
        if route:
            return route
    name = scene.evacplan_simulation.subject
    return next((r for r in preview[1] if r[-3] == name), preview[1][0])


FACES = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]


def blend_for(key, name, t):
    from . import _building_fires
    data = _building_fires.get(key)
    track = data[0][0].breathing.get(name) if data else None
    return track.blend(t) if track else (0,0,1.)


@cache
def passenger_span():
    pose = body(0,0,False,False,4)
    lo,hi = min(v.y for v in pose),max(v.y for v in pose)
    return (lo+hi)/2,hi-lo


def carry_for(key,name,t):
    from . import _building_fires
    data = _building_fires.get(key)
    if data:
        for job in reversed(data[0][0].carries):
            if name in (job.helper,job.person) and job.start<=t and (t<job.end+1 or job.delivered):
                return job
    return None


def body(phase, amplitude, holding, spray, mode=0, carrying=False):
    """Rigid segments between shoulder, elbow, hip, knee and foot."""
    vertices = []

    def block(a, b, w, d):
        a, b = Vector(a), Vector(b)
        center = (a + b) * 0.5
        tangent = (b - a) * 0.5
        side = Vector((0, tangent.z, -tangent.y)).normalized() * d
        for sign in (-1, 1):
            for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                vertices.append(center + tangent * sign + Vector((w * x, 0, 0)) + side * y)

    bob = abs(sin(phase)) * amplitude * 0.017
    if mode:
        # Local forward is -Y. Keep the same fourteen articulated blocks
        # in every pose, including shoes and the two face markings.
        if mode == breathing.LOW:
            hip, neck, top = (.05,.37+bob), (-.18,.62+bob), (-.24,.79+bob)
        elif mode == breathing.CRAWL:
            hip, neck, top = (.14,.245+bob), (-.20,.29+bob), (-.34,.40+bob)
        elif mode == 4:
            hip, neck, top = (.045,.09), (-.235,.20), (-.39,.27)
        else:
            hip, neck, top = (.07,.078), (-.27,.09), (-.45,.09)
        block((0,*hip),(0,*neck),.12,.07)
        block((0,*neck),(0,*top),.082,.078)
        for sign in (-1,1):
            x = sign*.065
            arm = sign*.148
            swing = sin(phase)*sign*min(1.,amplitude*1.6)
            lift = max(0.,cos(phase)*sign)*min(1.,amplitude*1.6)
            if mode == breathing.LOW:
                knee = (x,-.10-.055*swing,.218)
                foot = (x,.018-.12*swing,.048+.045*lift)
                elbow = (arm,-.13+.045*swing,.414+bob)
                hand = (arm,-.25+.08*swing,.303+bob)
                if spray or (holding and sign>0):
                    hand = (arm,-.33 if spray else -.17,.48 if spray else .42)
            elif mode == breathing.CRAWL:
                knee = (x,.11-.10*swing,.054+.046*lift)
                foot = (x,.31-.10*swing,.055+.025*lift)
                elbow = (arm,-.12+.05*swing,.173+bob)
                hand = (arm,-.24+.102*swing,.039+.052*max(0.,-cos(phase)*sign)*min(1.,amplitude*1.6))
                if spray or (holding and sign>0):
                    hand = (arm,-.37 if spray else -.17,.22)
            elif mode == 4:
                knee,foot = (x,.24,.14),(x,.32,-.035)
                elbow,hand = (arm,-.10,.115),(arm*.5,.04,.18)
            else:
                knee,foot = (x,.26,.055),(x,.45,.048)
                elbow,hand = (arm,-.12,.05),(arm,.055,.04)
            if carrying:
                elbow,hand = (arm,-.14,.42+bob),(arm,-.32,.42+bob)
            block((x,*hip),knee,.048,.048)
            block(knee,foot,.042,.042)
            block((x,foot[1],foot[2]-.04),(x,foot[1],foot[2]+.025),.045,.071)
            block((arm,*neck),elbow,.035,.04)
            block(elbow,hand,.031,.034)
        for x in (-.032,.032):
            y,z = {1:(-.292,.73+bob),2:(-.345,.421+bob),3:(-.39,.172),4:(-.30,.32)}[mode]
            block((x,y,z),(x,y,z+.022),.012,.01)
        return vertices
    block((0, 0, 0.43 + bob), (0, -0.015, 0.78 + bob), 0.12, 0.070)
    block((0, -0.015, 0.78 + bob), (0, -0.015, 0.985 + bob), 0.082, 0.078)
    for sign in (-1, 1):
        a = sin(phase) * amplitude * sign
        knee = (0.063 * sign, -0.093 * a, 0.24 + 0.023 * abs(a))
        ankle = (0.063 * sign, -0.185 * a, 0.043 + 0.065 * max(0, cos(phase) * sign) * amplitude)
        block((0.063 * sign, 0, 0.46 + bob), knee, 0.048, 0.048)
        block(knee, ankle, 0.042, 0.042)
        block(
            (ankle[0], ankle[1] - 0.02, ankle[2] - 0.04),
            (ankle[0], ankle[1] - 0.02, ankle[2] + 0.025),
            0.045,
            0.075,
        )
        elbow = (0.154 * sign, 0.072 * a, 0.56 + bob)
        hand = (0.155 * sign, 0.17 * a - 0.04, 0.39 + bob)
        if spray or (holding and sign == 1):
            elbow = (0.15 * sign, -0.1, 0.61 if spray else 0.56)
            hand = (0.11 * sign, -0.28 if spray else -0.17, 0.63 if spray else 0.42)
        if carrying:
            elbow,hand = (.154*sign,-.05,.55+bob),(.154*sign,-.25,.55+bob)
        block((0.145 * sign, 0, 0.74 + bob), elbow, 0.035, 0.04)
        block(elbow, hand, 0.031, 0.034)
    for x in (-0.032, 0.032):
        block((x, -0.095, 0.91 + bob), (x, -0.095, 0.935 + bob), 0.012, 0.008)
    return vertices


stride_cache={}


def posed_vertices(key, route, t, event):
    from . import route_pose
    _, _, _, dist = route_pose(route, t)
    i = bisect_right(route[1], dist)
    moving = 0 < i < len(route[1]) and t >= route[3] and route[0][i] != route[0][i - 1]
    cache=stride_cache.setdefault(key,{})
    if id(route[0]) not in cache:
        lengths=[0.]
        for a,b in zip(route[0],route[0][1:]):
            lengths.append(lengths[-1]+(b-a).length)
        cache[id(route[0])]=lengths
    lengths=cache[id(route[0])]
    metres=lengths[max(0,i-1)]
    if moving:
        metres+=(lengths[i]-metres)*(dist-route[1][i-1])/max(.000001,route[1][i]-route[1][i-1])
    phase = metres / max(0.001, route[4]) * tau * 1.35
    speed = (
        ((route[0][i] - route[0][i - 1]).length * route[2] / max(0.0001, route[1][i] - route[1][i - 1]))
        if moving
        else 0
    )
    hold = event and event["pickup"] <= t < event.get("drop", event.get("release", float("inf")))
    spraying = hold and any(a <= t < b for a, b in event.get("actions", ()))
    prev,mode,f = blend_for(key,route[-3],t)
    amplitude = min(1.3, speed / max(.001,route[4]) * 1.3)
    verts = body(phase,amplitude,hold,spraying,mode)
    if prev!=mode and f<1:
        old = body(phase,amplitude,hold,spraying,prev)
        verts = [v.lerp(w,f) for v,w in zip(old,verts)]
    job = carry_for(key,route[-3],t)
    if job and t>=job.lift and job.pickup<float("inf"):
        up = min(1.,(t-job.lift)/(job.pickup-job.lift))
        down = min(1.,max(0.,t-job.end))
        strength = up*up*(3-2*up)*(1-down*down*(3-2*down))
        if job.person==route[-3]:
            # Reclined, knees bent, resting across both forearms.
            from . import _building_fires
            track = _building_fires[key][0][0].breathing[job.helper]
            low = track.sample(min(t,job.end))[0]!=0
            y,z = (-.24,.39) if low else (-.15,.52)
            center,_ = passenger_span()
            cargo = [Vector((center-v.y,v.x+y*job.scale,v.z+z*job.scale))
                     for v in body(0,0,False,False,4)]
            moves = [v.lerp(w,strength) for v,w in zip(verts,cargo)]
            if job.rest is not None and down:
                angle = route_pose(route,t)[1]
                offset = Matrix.Rotation(-angle,3,'Z') @ job.rest * (down/route[4])
                moves = [v+offset for v in moves]
            return moves
        if strength>0:
            lifted = body(phase,amplitude,False,False,int(bool(mode)),True)
            return [v.lerp(w,strength) for v,w in zip(verts,lifted)]
    return verts


def animate(key, obj, route, t, event):
    if obj.type != "MESH" or (obj.name not in rigs.get(key, {}) and not any(tag in obj.data.name for tag in ("EvacPlan","EvacSim"))):
        return
    cache = rigs.setdefault(key, {})
    verts = posed_vertices(key,route,t,event)
    if obj.name not in cache:
        mesh = bpy.data.meshes.new("EvacSim · Движение")
        mesh.from_pydata(
            verts, [], [tuple(n + j for j in f) for n in range(0, len(verts), 8) for f in FACES]
        )
        for mat in obj.data.materials:
            if mat:
                mesh.materials.append(mat)
        if len(mesh.materials) > 1:
            for poly in mesh.polygons:
                if poly.index // 6 in (4, 9, 12, 13):
                    poly.material_index = 1
        cache[obj.name] = (obj, obj.data, mesh)
        obj.data = mesh
    else:
        mesh = cache[obj.name][2]
        mesh.vertices.foreach_set("co", [v for p in verts for v in p])
        mesh.update()


def restore_view(key):
    state = views.pop(key, None)
    if state:
        try:
            rv, pos, rot, dist, mode, _ = state
            rv.view_location, rv.view_rotation, rv.view_distance, rv.view_perspective = pos, rot, dist, mode
        except ReferenceError:
            pass


def reveal(key):
    for obj, layer in hidden.pop(key, []):
        try:
            obj.hide_set(False, view_layer=layer)
        except (RuntimeError, ReferenceError):
            pass


def reset(key):
    stride_cache.pop(key,None)
    rates.pop(key, None)
    restore_view(key)
    reveal(key)
    for obj, original, mesh in rigs.pop(key, {}).values():
        try:
            if obj.data == mesh:
                obj.data = original
            if mesh.users == 0:
                bpy.data.meshes.remove(mesh)
        except ReferenceError:
            pass


def camera(key, preview, t):
    from . import route_pose

    if key not in views:
        return
    rv, _, _, _, _, (scene, mode) = views[key]
    r = select_route(scene, preview)
    p, a, _, dist = route_pose(r, t)
    i = min(len(r[0]) - 1, bisect_right(r[1], dist))
    if i and r[0][i] == r[0][i - 1]:
        for j in range(i - 1, 0, -1):
            d = r[0][j] - r[0][j - 1]
            if d.length > 0.001:
                a = atan2(d.x, -d.y)
                break
    forward = Vector((sin(a), -cos(a), 0))
    h = r[4]
    prev,mode,f = blend_for(key,r[-3],t)
    heights = (.91,.74,.43,.17)
    offsets = (0.,.23,.31,.39)
    eye = p + forward*h*((1-f)*offsets[prev]+f*offsets[mode])
    eye.z += h*((1-f)*heights[prev]+f*heights[mode])
    try:
        rv.view_perspective = "PERSP"
        if mode == "EYES":
            direction = (forward - Vector((0, 0, 0.10))).normalized()
            rv.view_rotation = direction.to_track_quat("-Z", "Y")
            rv.view_distance = h * 0.5
            rv.view_location = eye + forward * 0.13 * h + direction * rv.view_distance
        else:
            rv.view_rotation = (forward - Vector((0, 0, 0.58))).to_track_quat("-Z", "Y")
            rv.view_distance = h * 2.7
            rv.view_location = eye
    except ReferenceError:
        views.pop(key, None)


class View(bpy.types.Operator):
    bl_idname = "evacplan.observe"
    bl_label = "Вид симуляции"
    mode: bpy.props.StringProperty()
    second: bpy.props.FloatProperty(default=0.)

    def execute(self, context):
        from . import _walkthroughs, preview_elapsed, meters_per_unit

        scene = context.scene
        cfg = scene.evacplan_simulation
        key = scene.as_pointer()
        preview = _walkthroughs[key]
        if self.mode == "SMOKE_EVENT":
            cfg.playhead = max(0.,min(1.,self.second/max(.001,preview[3])))
            return {"FINISHED"}
        active = context.active_object
        if active and any(r[-3] == active.name for r in preview[1]):
            cfg.subject = active.name
        if self.mode in ("FLOOR", "ALL"):
            reveal(key)
            cfg.slice_enabled = self.mode == "FLOOR"
            if cfg.slice_enabled:
                unit = meters_per_unit(scene)
                z = cfg.slice_z
                for o in list(context.visible_objects):
                    if o.type == "MESH" and o.evacplan_marker.kind == "NONE":
                        zs = [(o.matrix_world @ Vector(p)).z * unit for p in o.bound_box]
                        if min(zs) > z + 2.55 or max(zs) < z - 0.25:
                            hidden.setdefault(key, []).append((o, context.view_layer))
                            o.hide_set(True)
            return {"FINISHED"}
        restore_view(key)
        if self.mode=="CLEAR" and cfg.auto_slice:
            reveal(key)
            cfg.slice_enabled=False
        if self.mode != "CLEAR":
            rv = context.space_data.region_3d
            views[key] = (
                rv,
                rv.view_location.copy(),
                rv.view_rotation.copy(),
                rv.view_distance,
                rv.view_perspective,
                (scene, self.mode),
            )
            camera(key, preview, preview_elapsed(key))
        return {"FINISHED"}


def triangles(shader, verts, color):
    if verts:
        shader.bind()
        shader.uniform_float("color", color)
        batch_for_shader(shader, "TRIS", {"pos": verts}).draw(shader)


@cache
def cloud_shell():
    rings=[]
    for j in range(6):
        angle=tau*(j/10-.25)
        rings.append([Vector((cos(angle)*cos(i*tau/9),cos(angle)*sin(i*tau/9),sin(angle)))
                      for i in range(9)])
    return [v for a,b in zip(rings,rings[1:]) for i in range(9)
            for v in (a[i-1],a[i],b[i],a[i-1],b[i],b[i-1])]


def outdoor_smoke(shader,history,t,cfg,unit):
    flow=getattr(history,"flow",None)
    if not flow or not cfg.volumes or cfg.layer not in {"ALL","SMOKE"}:
        return
    clouds=[[] for _ in range(8)]
    for origin,p,r,density in flow.clouds(t):
        if not review.visible(cfg,origin.z*unit) or density<.012:continue
        out=clouds[min(7,int(16*density))]
        out.extend(p+v*(r/unit) for v in cloud_shell())
    gpu.state.face_culling_set("BACK")
    for i,verts in enumerate(clouds):
        if verts:triangles(shader,verts,(.37,.405,.45,.026+i*.023))


def volume(shader, data, t, cfg, size):
    history, points, unit = data
    flames, cores, clouds = [], [], [[], [], []]

    facade=getattr(getattr(history,"flow",None),"facade",None)
    def puff(out, p, r, h, skew, base,dy=0.):
        if getattr(history,"flow",None) and history.flow.excluded(p,max(r,abs(skew)+abs(dy))):
            return
        x, y, z = p
        z += base / unit
        ring = [(x + r / unit, y, z), (x, y + r / unit, z), (x - r / unit, y, z), (x, y - r / unit, z)]
        for a, b in zip(ring, ring[1:] + ring[:1]):
            out.extend((a, b, (x + skew / unit, y+dy/unit, z + h / unit), b, a, (x, y, z - r * 0.45 / unit)))

    if facade and cfg.layer!="SMOKE":
        for start,end,a,b,path in facade.events:
            if t<start or not history.burning(a,t):continue
            if not (review.visible(cfg,points[a].z*unit) or review.visible(cfg,points[b].z*unit)):continue
            for j,p in enumerate(path):
                if j/(len(path)-1)>(t-start)/(end-start):break
                phase=9*t-.75*j
                r=.17+.045*sin(phase)
                puff(flames,p,r,.31+.09*cos(phase),.055*sin(phase),0)
                puff(cores,p,r*.58,.22,.025*cos(phase),0)

    for i, k in enumerate(points):
        p = points[k]
        if not review.visible(cfg, p.z * unit):
            continue
        burning = history.burning(k, t)
        phase = i * 1.31
        if burning and cfg.layer != "SMOKE":
            sway = 0.13 * sin(6 * t + phase)
            dx=dy=0.
            if facade:
                tilt=facade.wind*(.09*facade.exposure.get(k,0)/(1+history.flow.speed*.12))
                dx,dy=tilt.x,tilt.y
            puff(flames, p, size * 0.42, 0.85 + 0.35 * sin(t * 9 + phase), sway+dx, 0.15,dy)
            puff(cores, p, size * 0.28, 0.42 + 0.17 * cos(t * 12 + phase), -sway+dx*.5, 0.10,dy*.5)
        if cfg.layer != "FIRE":
            if k in getattr(history,"outside",()):continue
            density = dynamics.obscurity(history,k,t)
            if density<=.01:
                continue
            layer = min(2, int(density*3))
            drift = .10*sin(.65*t+phase)
            if cfg.layered:
                lower=dynamics.obscurity(history,k,t,.45)
                if lower>.08:
                    puff(clouds[min(2,int(lower*3))],p,size*(.32+.54*lower),.9,drift,.32)
            puff(
                clouds[layer],
                p + Vector((drift,.07*cos(.58*t+phase),0))/unit,
                size * (.55+.55*density),
                .32+.60*density+.08*sin(t+phase),
                .16*cos(.7*t+phase),
                2.40-1.10*density+.11*sin(phase+.7*t),
            )
    gpu.state.face_culling_set("NONE")
    for verts, color in zip(clouds, ((.55,.59,.63,.07),(.37,.40,.44,.14),(.21,.23,.26,.23))):
        triangles(shader, verts, color)
    shards=[v for tri in history.flow.glass.fragments(t,unit)
            if review.visible(cfg,tri[0].z*unit) for v in tri]
    if shards:
        triangles(shader,shards,(.54,.9,1.,.8))
    triangles(shader, flames, (1, 0.17, 0.015, 0.47))
    triangles(shader, cores, (1, 0.75, 0.07, 0.85))
    gpu.state.face_culling_set("BACK")
    outdoor_smoke(shader,history,t,cfg,unit)


def stream(shader, event, point, height, t):
    for (begin, end), target in zip(event.get("actions", ()), event.get("targets", ())):
        if not begin <= t < end:
            continue
        start = point + Vector((0, 0, 0.62 * height))
        end_point = target + Vector((0, 0, 0.12 * height))
        vertices = []
        for i in range(55):
            u = (i / 55 + 2.6 * t) % 1
            p = start.lerp(end_point, u)
            p.z += height * (u * (1 - u) * 0.3 + u * 0.06 * sin(i * 7))
            p.x += u * 0.065 * height * cos(i * 4)
            p.y += u * 0.065 * height * sin(i * 4)
            r = height * 0.013
            vertices.extend(
                (
                    p + Vector((r, 0, 0)),
                    p + Vector((0, r, 0)),
                    p + Vector((0, 0, r)),
                    p - Vector((r, 0, 0)),
                    p - Vector((0, r, 0)),
                    p - Vector((0, 0, r)),
                )
            )
        gpu.state.face_culling_set("NONE")
        triangles(
            shader, vertices, (0.25, 0.78, 1, 0.95) if event.get("hose") else (0.96, 0.96, 0.85, 0.95)
        )
        gpu.state.face_culling_set("BACK")


def hud():
    from . import (
        _walkthroughs,
        _walk_summaries,
        _building_fires,
        preview_elapsed,
        route_pose,
        meters_per_unit,
    )

    scene = bpy.context.scene
    key = scene.as_pointer()
    cfg = scene.evacplan_simulation
    if key not in _walkthroughs or not cfg.minimap or not bpy.context.space_data.overlay.show_overlays:
        return
    t = preview_elapsed(key)
    routes = _walkthroughs[key][1]
    summary = _walk_summaries[key]
    unit = meters_per_unit(scene)
    height = (
        cfg.slice_z
        if cfg.slice_enabled
        else route_pose(select_route(scene, _walkthroughs[key]), t)[0].z * unit
    )
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")

    def tile(out, x, y, w, h):
        out.extend(((x, y), (x + w, y), (x + w, y + h), (x, y), (x + w, y + h), (x, y + h)))

    def label(x, y, msg):
        blf.position(0, x, y, 0)
        blf.size(0, 12)
        blf.color(0, 0.92, 0.97, 1.0, 1.0)
        blf.draw(0, msg)

    old = gpu.state.blend_get()
    gpu.state.blend_set("ALPHA")
    try:
        panel = []
        tile(panel, 22, 44, 240, 240)
        triangles(shader, panel, (0.016, 0.031, 0.065, 0.9))
        label(34, 264, f"ПЛАН   {height:.1f} м       {t:.1f} с")
        layers = [[], [], [], [], [], []]
        data = _building_fires.get(key)
        if data:
            (hist, pts, _), base = data
            values = [
                (p, 2 if hist.burning(k, t + base) else 1 if dynamics.obscurity(hist,k,t+base)>0 else 0)
                for k, p in pts.items()
                if abs(p.z * unit - height) < 0.35
            ]
        else:
            values = [(p, 0) for r in routes for p in r[0] if abs(p.z * unit - height) < 0.35]
        for r in routes:
            for i in range(r[-1]):
                p = route_pose(r, t, i)[0]
                if abs(p.z * unit - height) < 0.35:
                    track = hist.breathing.get(r[-3]) if data else None
                    fallen = track and track.down is not None and t>=track.down
                    job = carry_for(key,r[-3],t) if fallen else None
                    if job and job.delivered and t>=job.end:
                        values.append((p+job.rest,4))
                    else:
                        values.append((p, 5 if fallen else 3))
        values += [
            (o.matrix_world.translation, 4)
            for o in scene.objects
            if o.evacplan_marker.kind in ("EXIT", "RESERVE", "TECH")
            and abs(o.matrix_world.translation.z * unit - height) < 1.5
        ]
        if values:
            xs, ys = [p.x for p, _ in values], [p.y for p, _ in values]
            factor = min(206 / max(0.01, max(xs) - min(xs)), 126 / max(0.01, max(ys) - min(ys)))
            cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            for p, i in values:
                size = max(1, min(9, 0.47 * factor / unit)) if i < 3 else 5 + i - 3
                tile(
                    layers[i],
                    142 + (p.x - cx) * factor - size / 2,
                    188 + (p.y - cy) * factor - size / 2,
                    size,
                    size,
                )
        for verts, c in zip(
            layers,
            (
                (0.13, 0.21, 0.3, 1),
                (0.42, 0.51, 0.61, 1),
                (1, 0.19, 0.04, 1),
                (0.19, 0.8, 1, 1),
                (0.24, 1, 0.48, 1),
                (1, .14, .75, 1),
            ),
        ):
            triangles(shader, verts, c)
        bars = []
        horizon = max(1, summary.duration, t)
        for i in range(70):
            second = horizon * i / 69
            if second <= t:
                tile(bars, 36 + i * 3, 56, 2.7, 1 + 35 * summary.arrived_at(second) / max(1, summary.total))
        triangles(shader, bars, (0.12, 0.81, 0.65, 1))
        label(34, 101, f"ДОШЛИ     {summary.arrived_at(t)} / {summary.total}")
        down = sum(b.down is not None and b.down<=t for b in summary.breathing.values())
        down -= sum(j.delivered and j.end<=t for j in summary.carries)
        if down:
            label(148,101,f"Без сознания {down}")
    finally:
        gpu.state.blend_set(old)


def panel(box, scene, preview, t):
    from . import meters_per_unit, _building_fires, _rescue_events, tool_at

    cfg = scene.evacplan_simulation
    key = scene.as_pointer()
    box.prop(cfg, "play_rate", expand=True)
    row = box.row()
    row.prop(cfg, "minimap")
    row.prop(cfg, "volumes")
    if bpy.context.active_object and any(r[-3] == bpy.context.active_object.name for r in preview[1]):
        box.label(text="Наблюдение за выделенным человеком")
    else:
        box.prop_search(cfg, "subject", scene, "objects", text="Человек")
    row = box.row(align=True)
    for mode, name in (("EYES", "От лица"), ("FOLLOW", "Следить"), ("CLEAR", "Сброс")):
        row.operator("evacplan.observe", text=name).mode = mode
    row = box.row(align=True)
    row.prop(cfg, "slice_z", text="Z, м")
    row.operator("evacplan.observe", text="Этаж").mode = "FLOOR"
    row.operator("evacplan.observe", text="Все").mode = "ALL"
    r = select_route(scene, preview)
    building = _building_fires.get(key)
    ((hist, points, unit), base) = building if building else ((None, {}, meters_per_unit(scene)), 0)
    distance, speed, smoke, fatigue, vis, wait = dynamics.profile(scene, r, t, hist, base, points, unit)
    sub = box.box()
    sub.label(text=r[-3], icon="USER")
    arrived = t >= r[3] + r[1][-1] / r[2]
    status = ("Дошёл" if r[-2] else "Путь закрыт") if arrived else ("Движение" if speed else "Ожидание")
    if t<r[3]:
        status=f"До старта {r[3]-t:.1f} с"
    event = tool_at(_rescue_events.get(key, {}).get(r[-3]), t)
    if event and any(a <= t < b for a, b in event.get("actions", ())):
        status = "Тушит проход"
    if hist and r[-3] in hist.confusion:
        start, end = hist.confusion[r[-3]]
        if start <= t < end:
            status = "Потерял ориентир"
    track = hist.breathing.get(r[-3]) if hist else None
    if track:
        mode,value = track.sample(t)
        label = "Доза FED" if track.measured else "Учебная доза"
        sub.progress(type="BAR",factor=min(1.,value/track.limit),
                     text=f"{label} · {value:.3g} / {track.limit:g}")
        shown = set()
        for j,(when,pose) in enumerate(track.changes):
            if not pose or pose in shown:
                continue
            shown.add(pose)
            op = sub.operator("evacplan.observe",icon="TIME",
                              text=f"{breathing.LABELS[pose]} · {max(0.,when):.1f} с")
            op.mode = "SMOKE_EVENT"
            end = track.changes[j+1][0] if j+1<len(track.changes) else preview[3]
            op.second = min(max(0.,when)+.8,when+(end-when)*.9)
        if mode == breathing.DOWN:
            status = f"Без сознания с {max(0.,track.down):.1f} с"
        elif mode and not (arrived and r[-2]):
            status = ("На четвереньках" if mode==breathing.CRAWL and not speed
                      else breathing.LABELS[mode])
    if hist:
        if r[-3] in hist.injuries and hist.injuries[r[-3]]<=t:
            sub.label(text="Травма в толпе",icon="ERROR")
        if r[-3] in hist.fatal and hist.fatal[r[-3]]<=t:
            sub.label(text="Условная гибель в сценарии",icon="ERROR")
        for job in hist.carries:
            if r[-3] not in (job.person,job.helper):
                continue
            patient = r[-3]==job.person
            if job.pickup<float("inf"):
                sub.label(text=f"Ширина при переноске · {job.width:.2f} м")
                op = sub.operator("evacplan.observe",icon="TIME",text=f"Подъём · {job.lift:.1f} с")
                op.mode = "SMOKE_EVENT"
                op.second = job.lift+.05
                op = sub.operator("evacplan.observe",icon="TIME",text=f"Переноска · {job.pickup:.1f} с")
                op.mode = "SMOKE_EVENT"
                op.second = min(job.pickup+.6,job.end)
            if job.delivered:
                op = sub.operator("evacplan.observe",icon="TIME",text=f"В зоне · {job.end:.1f} с")
                op.mode = "SMOKE_EVENT"
                op.second = job.end+1.05
            if job.start<=t<job.end:
                sub.label(text=("Помощник · "+job.helper if patient else "Помогает · "+job.person))
                if t>=job.pickup:
                    status = "Несут в зону" if patient else "Несёт пострадавшего"
                elif t>=job.lift:
                    status = "Поднимают" if patient else "Поднимает"
                elif not patient:
                    status = "Идёт на помощь"
            if job.delivered and t>=job.end and patient:
                status = "В безопасной зоне"
                sub.label(text=f"Доставил · {job.helper} · {job.end:.1f} с")
    sub.label(text=f"{status} · {distance:.1f} м · {speed:.2f} м/с")
    if not track or mode!=breathing.DOWN:
        sub.label(text=f"Цель · {r[-2] or 'ищет проход'}")
    field = getattr(hist,"measurements",None)
    if field:
        sub.label(text=f"В дыму {smoke:.1f} с")
        step = max(0,bisect_right(r[1],(t-r[3])*r[2])-1)
        node = hist.lookup.get(tuple(r[0][step]))
        if node is None and step+1<len(r[0]):
            node = hist.lookup.get(tuple(r[0][step+1]))
        from . import engineering
        engineering.person(sub,hist,r,base,t,node)
        temp,visibility = field.readings(node,base+t)
        if temp is None and visibility is None:
            sub.label(text="FDS · нет местного замера")
        else:
            values = []
            if temp is not None:
                values.append(f"{temp:.1f} °C")
            if visibility is not None:
                values.append(f"обзор {visibility:.1f} м")
            sub.label(text="FDS · "+" · ".join(values))
            if base+t>field.times[-1]:
                sub.label(text=f"Последний замер · {field.times[-1]:g} с")
        turns = bisect_right(field.turns.get(r[-3],()),t)
        if turns:
            sub.label(text=f"Смен маршрута по FDS · {turns}")
    else:
        sub.label(text=f"В дыму {smoke:.1f} с · обзор ≈ {vis:.1f} м")
    sub.progress(type="BAR", factor=fatigue / 100, text=f"Усталость ≈ {fatigue:.0f}%")
    sub.label(text=f"Остановки · {wait:.1f} с")
    if hist and r[-3] in hist.partners:
        sub.label(text="Пара · " + hist.partners[r[-3]])
    if event and t >= event["pickup"] and "charges" in event:
        used = (
            sum(end <= t for _, end in event.get("actions", ()))
            if "actions" in event
            else int(t >= event["finish"])
        )
        sub.label(text=f"Запас · {event['charges'] - used} из {event['charges']}")
    sub.label(text="Учебные оценки, без валидации")
