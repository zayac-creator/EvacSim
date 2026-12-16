"""Live pedestrian overlay. Values are visual weights, not calibrated densities."""
from math import floor

STEP = .20
PALETTE = ((.02,.1,1,0), (.01,.36,1,.57), (0,1,.92,.77),
           (.02,.96,.08,.86), (1,.94,0,.91), (1,.29,0,.94), (.95,.015,.005,.96))
LEVELS = (0, .09, .36, .90, 1.45, 2.1, 2.8)


def color(weight):
    for i in range(1, len(LEVELS)):
        if weight < LEVELS[i]:
            t = (weight-LEVELS[i-1]) / (LEVELS[i]-LEVELS[i-1])
            return tuple(a+(b-a)*t for a,b in zip(PALETTE[i-1], PALETTE[i]))
    return PALETTE[-1]


def surface(routes, elapsed, unit, settings):
    from . import route_pose, review
    field = {}
    # Use the strongest sample per person, so waiting creates no artificial crowd.
    span = min(settings.flow_tail, elapsed)
    steps = min(12, max(1, round(span*5))) if span else 0
    for route in routes:
        for index in range(route[-1]):
            personal = {}
            for n in range(steps+1):
                age = span*n/max(steps,1)
                p, _, t, distance = route_pose(route, elapsed-age, index)
                if route[-2] and t >= 0 and distance >= route[1][-1]:
                    continue
                z = round(p.z*unit, 1)
                if not review.visible(settings, z):
                    continue
                x,y = p.x*unit/STEP, p.y*unit/STEP
                strength = 1 if not n else .65*(1-age/settings.flow_tail)
                for i in range(floor(x)-3, floor(x)+5):
                    dx = (i-x)**2
                    for j in range(floor(y)-3, floor(y)+5):
                        v = 1-(dx+(j-y)**2)/16
                        if v > 0:
                            k = (i,j,z)
                            personal[k] = max(personal.get(k,0), strength*v*v)
                if t <= 0:
                    break
            for k,v in personal.items():
                field[k] = field.get(k,0)+v
    cells = {(x-i,y-j,z) for x,y,z in field for i,j in ((0,0),(1,0),(0,1),(1,1))}
    vertices, colors, triangles, ids = [], [], [], {}
    for x,y,z in cells:
        quad = []
        for k in ((x,y,z),(x+1,y,z),(x+1,y+1,z),(x,y+1,z)):
            if k not in ids:
                ids[k] = len(vertices)
                vertices.append((k[0]*STEP/unit,k[1]*STEP/unit,(z+.055)/unit))
                colors.append(color(field.get(k,0)))
            quad.append(ids[k])
        a,b,c,d = quad
        triangles.extend(((a,b,c),(a,c,d)))
    return vertices, colors, triangles


def draw(routes, elapsed, unit, settings):
    import gpu
    from gpu_extras.batch import batch_for_shader
    vertices, colors, triangles = surface(routes, elapsed, unit, settings)
    if triangles:
        shader = gpu.shader.from_builtin("SMOOTH_COLOR")
        batch = batch_for_shader(shader,"TRIS",{"pos":vertices,"color":colors},indices=triangles)
        shader.bind()
        batch.draw(shader)
