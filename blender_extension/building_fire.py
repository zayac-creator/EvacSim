"""Connected floor and stair graphs for the educational building preview."""
from heapq import heappop, heappush
from math import ceil
from types import SimpleNamespace

from mathutils import Vector

from .simulation import distances, fire_history, ScenarioResult, smoke_sprinklers
from .analysis_results import DEPARTURE_INTERVAL
from . import dynamics, fds_motion, breathing


def run(context, stairs, unit, base, events, design_level=None, probes_only=False, extra_fire=None):
    from . import (MARKERS, PEOPLE_KINDS, EXIT_KINDS, ACTIVE_EXIT_KINDS, behavior_delay, personal_delay,
                   clear_walk_segment, occupant_count, scenario_grid, _manual_actions, tool_range,
                   charges_left)

    scene = context.scene
    cfg = scene.evacplan_simulation
    detailed = cfg.detailed or cfg.extended
    deps = context.evaluated_depsgraph_get()
    markers = [o for o in context.visible_objects if o.evacplan_marker.kind in MARKERS
               and o.evacplan_marker.kind != "STAIR"]
    levels = [] if design_level is None else [design_level]
    for _, pts in stairs:
        for p in (pts[0], pts[-1]):
            if all(abs(p.z-z)*unit > .12 for z in levels):
                levels.append(p.z)
    levels.sort()
    if not levels:
        levels = [scene.cursor.location.z]
    points, neighbors, walk = {}, {}, {}
    stair_speed = {}

    def add(key, point):
        points[key] = point
        neighbors[key] = []
        walk[key] = []
        return key

    def link(a, b, passable=True, speed=None):
        for x, y in ((a,b),(b,a)):
            neighbors[x].append(y)
            if passable:
                walk[x].append(y)
                if speed:
                    stair_speed[x,y] = speed

    anchors = [o.matrix_world.translation for o in markers] + [p for _, pts in stairs for p in pts]
    floors = []
    for i, z in enumerate(levels):
        grid, adjacency = scenario_grid(context, anchors, z, unit, .5)
        ids = {cell: add((i,*cell), pt) for cell, pt in grid.items()}
        floors.append(list(ids.values()))
        for cell, others in adjacency.items():
            for other in others:
                if cell < other:
                    link(ids[cell], ids[other])

    def nearest(point, keys):
        return min(keys, key=lambda k: (points[k]-point).length_squared, default=None)

    def level_index(p):
        return min(range(len(levels)), key=lambda i: abs(levels[i]-p.z))

    descent=[]
    for idx, (obj, path) in enumerate(stairs):
        sampled = [path[0]]
        for a,b in zip(path,path[1:]):
            n = max(1, ceil((a-b).length*unit/.5))
            sampled.extend(a.lerp(b,k/n) for k in range(1,n+1))
        keys = [add((-idx-1,j,0),p) for j,p in enumerate(sampled)]
        enabled = not obj.evacplan_marker.exit_blocked
        for a,b in zip(keys,keys[1:]):
            if clear_walk_segment(scene,deps,points[a],points[b],unit,heights=(.65,1.25)):
                link(a,b,enabled,obj.evacplan_marker.stair_speed)
        if enabled and all(b in walk[a] for a,b in zip(keys,keys[1:])):
            top=max((keys[0],keys[-1]),key=lambda k:points[k].z)
            if abs(sampled[0].z-sampled[-1].z)*unit>.5:
                descent.append(top)
        # Horizontal portions of the marked route may share a landing with other flights.
        for key in keys:
            p = points[key]
            i = level_index(p)
            if abs(p.z-levels[i])*unit > .12:
                continue
            for other in floors[i]:
                if key==keys[-1] and len(keys)>1 and points[keys[-2]].z>p.z+.05/unit:
                    # Step off the bottom tread before turning back beside the flight.
                    if (points[other]-p).xy.dot((points[keys[-2]]-p).xy)>0:
                        continue
                if (p-points[other]).length*unit < .78 and clear_walk_segment(scene,deps,p,points[other],unit):
                    link(key,other,enabled)

    if probes_only:
        return points, walk

    def floor_node(o):
        p = o.matrix_world.translation.copy()
        i = level_index(p)
        if o.evacplan_marker.kind in {"SPRINKLER","DETECTOR"}:
            i = max((j for j, z in enumerate(levels) if z <= p.z + .05/unit), default=0)
        p.z = levels[i]
        options = [k for k in floors[i] if (points[k]-p).length*unit <= 1
                   and clear_walk_segment(scene,deps,p,points[k],unit)]
        return nearest(p,options)

    sources, sprinklers, people, exits = [], [], [], []
    primary, fallback, assembly, equipment, closed = {}, {}, {}, {}, set()
    for o in markers:
        m = o.evacplan_marker
        if m.kind == "FIRE":
            key = nearest(o.matrix_world.translation,points)
            if key is not None and (points[key]-o.matrix_world.translation).length*unit <= 2:
                sources.append(key)
            continue
        node = floor_node(o)
        if m.kind in PEOPLE_KINDS:
            people.append((o,node))
        if node is None:
            continue
        if m.kind in EXIT_KINDS:
            exits.append(o)
            if m.exit_blocked:
                closed.update(k for k in floors[node[0]] if (points[k]-points[node]).length*unit <= .7)
            elif m.kind != "WINDOW_EXIT" or node[0] == 0:
                (primary if m.kind in ACTIVE_EXIT_KINDS else fallback)[node] = o.name
        elif m.kind == "SAFE_ZONE":
            assembly[node] = o.name
        elif m.kind in {"EXTINGUISHER", "FIRE_HOSE"} and tool_range(m) > 0:
            if m.kind == "FIRE_HOSE" or charges_left(scene, o):
                equipment.setdefault(node, []).append(o)
        elif m.kind == "SPRINKLER" and m.sprinkler_operating and m.equipment_range > 0:
            # Water stays on the installation floor, even beside a stair opening.
            grid = {k: [n for n in neighbors[k] if n[0] == node[0]] for k in floors[node[0]]}
            cells = {k for k,d in distances(grid,[node]).items() if d*.5 <= m.equipment_range}
            sprinklers.append((o.name, node, cells))
    if design_level is not None:
        return points, walk, people, exits, closed, levels, assembly, sources
    if extra_fire is not None:
        node=nearest(extra_fire,points)
        if node is None or (points[node]-extra_fire).length*unit>.65:
            raise ValueError("Очаг вне расчётной сетки")
        if node not in sources:
            sources.append(node)
    if not sources and any(o.evacplan_marker.kind=="FIRE" for o in markers):
        raise ValueError("Для очага не найдена клетка пола или ступень.")
    manual = []
    protected = set(sources)
    for t, xyz, radius, name in _manual_actions.get(scene.as_pointer(), ()):
        node = nearest(Vector(xyz), points)
        if node is not None:
            area = {k for k,d in distances(neighbors,[node]).items() if d*.5 <= radius}
            manual.append((t,area if name == "Акустическое тушение" else area-protected))
    from . import advanced
    gates,doors,slabs=advanced.structures(context,points,neighbors,unit)
    from .airflow import Flow
    fuel=set()
    air,spread,step=dynamics.environment(context.visible_objects,points,neighbors,closed,unit,fuel)
    if not detailed and not doors:
        step=3
    flow=Flow(context,points,unit,air,spread,sources,.5,closed,fuel)
    sources,spread=flow.sources,flow.spread
    measurements = fds_motion.build(context,points,walk,unit)
    flow.glass.bind(measurements)
    measured_triggers={}
    if measurements and cfg.feedback:
        for _,k,_ in sprinklers:
            if k not in measurements.owners:continue
            col=measurements.columns[measurements.owners[k]].get("VISIBILITY")
            if col is not None:
                measured_triggers[k]=None
                for when,row in zip(measurements.times,measurements.samples):
                    if row[col]<=cfg.risk_visibility:
                        measured_triggers[k]=when
                        break
    def solve():
        flow.glass.reset()
        # New ignition upstairs can activate another head. Re-run until the
        # schedules settle, without accumulating obsolete watering events.
        if flow.facade:
            flow.facade.events.clear()
        smoke_step=None if detailed or doors else 1.
        haze=flow.smoke(gates,smoke_step)
        previous=None
        for _ in range(len(sprinklers)+2):
            trigger=haze.copy()
            for k,when in measured_triggers.items():
                if when is None:trigger.pop(k,None)
                else:trigger[k]=when
            schedule,wet,actions=smoke_sprinklers(trigger,sprinklers)
            if previous==schedule:break
            previous=schedule
            flames,cleared=fire_history(spread,sources,step,manual+actions,(),gates,flow.facade)
            if not (flow.fuel or flow.glass.panes or (flow.facade and flow.facade.events)):break
            haze=flow.smoke(gates,smoke_step,flames)
        return haze,flames,cleared,schedule,wet
    smoke,fire,cleared,times,watered=solve()
    result = ScenarioResult(smoke,fire,[],max(smoke.values(),default=0),cleared,{},False,None,times,watered)
    result.opened,result.fallen,result.debris={},{},set()
    result.debris_time={}
    result.injuries,result.fatal={},{}
    result.levels=levels
    result.layered=cfg.layered
    flow.attach(result)
    from .bim import access
    occupied={o.name:k for o,k in people if occupant_count(o.evacplan_marker)}
    result.access={}
    result.floor_access={}
    for i,z in enumerate(levels):
        on_floor={name:k for name,k in occupied.items() if k is not None and k[0]==i}
        if not on_floor:continue
        graph={k:[n for n in edges if abs(points[n].z-z)*unit<.12]
               for k,edges in walk.items() if abs(points[k].z-z)*unit<.12}
        portals=[k for k in [*primary,*descent] if k in graph]
        counts=access(graph,on_floor.values(),portals,closed)
        result.access.update({name:counts[k] for name,k in on_floor.items()})
        result.floor_access[round(z*unit,2)]=len(portals)
    result.access.update({name:0 for name,k in occupied.items() if k is None})
    result.measurements = measurements
    fds = result.fds = measurements if cfg.fds_motion else None
    if measurements:
        from .risk_times import loss_time
        starts = {k for o,k in people if occupant_count(o.evacplan_marker)}
        result.blocking = loss_time(walk, starts, assembly or primary, closed, measurements,
                                    cfg.risk_visibility)
    result.lookup = {tuple(p):k for k,p in points.items()}
    result.partners = {}
    result.queues = {}
    result.confusion = {}
    result.breathing = {}
    result.detectors = {o.name:smoke.get(floor_node(o)) for o in markers if o.evacplan_marker.kind=="DETECTOR"}
    alarm = min((t for t in result.detectors.values() if t is not None),default=base)
    traffic = dynamics.Traffic(points,unit)
    grid_points = points
    nav = None
    if cfg.theta or cfg.extended:
        from .theta import Router
        from copy import copy
        points = points.copy()
        if fds:
            fds = copy(fds)
            fds.owners = fds.owners.copy()
        nav = Router(context,points,walk,unit,result,traffic,closed,fds)
        traffic.theta = True

    def cell(key):
        return nav.cell(key) if nav else key

    def travel(a,b,speed):
        return max(.001,(points[a]-points[b]).length*unit/min(speed,stair_speed.get((a,b),speed)))

    clearance = nav
    def search(start, goals, now, speed, forecast=False, avoid=(), dry=False, width=0.):
        nonlocal clearance
        if not goals:
            return []
        if nav and not dry:
            return nav.search(start,goals,now,speed,travel,forecast,avoid,width)
        if width and clearance is None:
            from .theta import Router
            clearance=Router(context,points,walk,unit,result,traffic,closed,fds)
        frame = fds.index(now) if fds else -1
        queue, cost, parent = [(0,start)], {start:0}, {}
        while queue:
            elapsed, a = heappop(queue)
            if elapsed != cost[a]:
                continue
            if a in goals:
                path = [a]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                return path[::-1]
            for b in walk[a]:
                if b in closed or b in avoid:
                    continue
                if width and not clearance.fits(a,b,width):
                    continue
                if nav and a[0]>=0 and a[0]==b[0] and not nav.line(a,b):
                    continue
                step = travel(a,b,speed)
                if fds:
                    pace = fds.motion(a,b,frame)
                    if not pace:
                        continue
                    step /= pace
                t = now+elapsed+step if forecast else now
                if not dry and result.burning(b,t):
                    continue
                candidate = elapsed+step
                if candidate < cost.get(b,float("inf")):
                    cost[b],parent[b] = candidate,a
                    heappush(queue,(candidate,b))
        return []

    goals = [assembly] if assembly else [primary,fallback]

    def operating_path(node, tool, now, speed, deployed=0.0):
        """Approach the current fire front, even when several steps are burning."""
        hose = tool.evacplan_marker.kind == "FIRE_HOSE"
        limit = tool_range(tool.evacplan_marker)
        for group in goals:
            dry = search(node, group, now, speed, avoid=protected, dry=True)
            if not dry:
                # A source on a narrow flight remains impassable even after
                # the spreading fire on the approach has been suppressed.
                dry = search(node, group, now, speed, dry=True)
            block = next((k for k in dry[1:] if result.burning(k, now)), None)
            if block is None or any(p.pending and block in p.pending for p in states):
                continue
            prefix = dry[:dry.index(block)]
            if block in protected and not any(k in result.fire and result.fire[k] > now for k in prefix):
                continue
            length = deployed
            for i, stand in enumerate(prefix):
                if i:
                    length += (points[stand]-points[prefix[i-1]]).length * unit
                reach = min(2.0, limit-length) if hose else limit
                gap = (points[stand]-points[block]).length * unit
                # Leave enough range to cover the next burning steps in one pass.
                if gap > min(reach, 1.5) + 1e-5:
                    continue
                if not clear_walk_segment(scene, deps, points[stand], points[block], unit,
                                          heights=(.65, 1.25)):
                    continue
                if block in protected and i == 0:
                    break
                return prefix[:i+1], reach, dry[len(prefix):]
        return None

    def burning_area(stand, section, reach, now, portable):
        # A burst covers only consecutive burning samples along the chosen path.
        area = set()
        for cell in section:
            if cell in protected or not result.burning(cell, now):
                break
            if (points[cell]-points[stand]).length*unit > reach + 1e-5:
                break
            if not clear_walk_segment(scene, deps, points[stand], points[cell], unit,
                                      heights=(.65, 1.25)):
                break
            area.add(cell)
            if portable and len(area) == 4:
                break
        return area

    def staging_path(node, now, speed):
        # While a teammate works ahead, approach on the same level. Stop
        # short of their station and never queue on a sloping flight.
        stations = {p.route[-1] if p.route else p.node for p in states
                    if p.held and (p.pending or p.approaching)}
        if not stations:
            return []
        path = search(node, stations, now, speed)
        if not path:
            return []
        stop = path[-1]
        prefix = []
        arrival = now
        for previous, cell in zip(path, path[1:]):
            arrival += travel(previous,cell,speed)
            if (abs(points[cell].z-points[node].z)*unit > .12
                    or (points[cell]-points[stop]).length*unit < 2
                    or result.burning(cell, arrival)):
                break
            prefix.append(cell)
        return prefix

    # Advance agents in one chronological queue so tool pickup and clearing are shared.
    states, queue = [], []
    from .rescue import Rescue
    rescue = Rescue(result,cfg,points,walk,assembly,closed,nav,base,unit,search,
                    lambda p,q: (nav is None or nav.clear(p,q))
                    and clear_walk_segment(scene,deps,p,q,unit))
    for o,node in people:
        m=o.evacplan_marker
        for j in range(occupant_count(m)):
            role = m.role if detailed else "CUSTOM"
            delay=personal_delay(scene,m)+behavior_delay(scene)+j*DEPARTURE_INTERVAL+dynamics.DELAY[role]
            if detailed and cfg.wait_for_alarm:
                delay += max(0,alarm-base)
            pos=o.matrix_world.translation.copy()
            pos.z=levels[level_index(pos)]
            state=SimpleNamespace(node=node, path=[pos], costs=[0.0], delay=delay,
                                  speed=m.walking_speed*dynamics.SPEED[role],
                                  role=role,meet=None,helper=None,partner=None,waited=0.,metres=0.,
                                  stress=m.stress if detailed else 0,
                                  actor=o.name if not j else f"{o.name} · {j+1}", destination=None,
                                  height=abs(o.scale.z) if m.kind=="PERSON" else 1.7/unit,
                                  route=[],tool=None,pending=None,held=None,deployed=0.0,
                                  approaching=False,staged=False,revision=0,fds_frame=-1,
                                  haze=0.,exposure=0.,last_time=base,last_node=node,next_detour=0.)
            state.breath = None
            state.team=m.team.strip()
            state.load=state.pressure=0.
            state.checked=base+delay
            state.job = state.patient = None
            state.carrying = False
            state.span = abs(o.matrix_world.to_scale().x)*unit if m.kind=="PERSON" else 1.7
            state.width = max(.38*state.span,abs(o.dimensions.x)*unit) if m.kind=="PERSON" else .38*state.span
            state.retry = 0.
            state.queue_replans = 0
            if cfg.smoke_response:
                state.breath = breathing.Exposure(result,node,base,cfg)
                result.breathing[state.actor] = state.breath
            if node is not None:
                length=(points[node]-pos).length
                if nav and role!="LIMITED" and length>1e-6:
                    state.node=nav.waypoint(pos,node)
                    length=0.
                if length>1e-6:
                    state.path.append(points[node])
                    state.costs.append(length)
                depart = base+delay+length*unit/state.speed
                traffic.hold(state.node,base,depart,len(states))
                state.depart = depart
                first = depart
                if rescue.enabled and delay>1:
                    first = min(depart,max(base+1,smoke.get(node,depart)))
                    if fds and node in fds.owners:
                        first = min(base+1,depart)
                heappush(queue,(first,len(states)))
            states.append(state)
    if len(states)>500:
        raise ValueError("Лимит 500 человек.")
    if detailed:
        dynamics.assist(states,search,base)
        result.partners = {p.actor:p.partner for p in states if p.partner}
    waiting = set()
    checked_waiting = base
    revision = 0
    if fds:
        for when in fds.reopened:
            if when > base:
                heappush(queue, (when, -2))
    for when in set(result.cleared.values()):
        if when > base:
            heappush(queue, (when, -1))
    while queue:
        now,index=heappop(queue)
        if slabs and advanced.collapse(result,slabs,now,closed):
            revision+=1
        # A stranded person can collapse while others are still evacuating.
        if rescue.enabled and waiting and now>=checked_waiting+1:
            checked_waiting=now
            for pending in tuple(waiting):
                stalled=states[pending]
                stalled.breath.advance(cell(stalled.node),now)
                if stalled.breath.down is not None:
                    waiting.remove(pending)
                    heappush(queue,(now,pending))
        if index < 0:
            if index == -1:
                revision += 1
            for pending in waiting:
                person = states[pending]
                cost = (now-base-person.delay)*person.speed/unit
                if cost > person.costs[-1]:
                    person.path.append(points[person.node])
                    person.costs.append(cost)
                heappush(queue, (now, pending))
            waiting.clear()
            continue
        s=states[index]
        a=s.node
        if cfg.extended:
            advanced.crowd(s,states,traffic,index,now,unit,result,base)
        posture = breathing.UP
        if s.breath:
            if now<base+s.delay and now<s.depart:
                s.breath.advance(cell(s.last_node),now)
                if s.breath.down is None:
                    heappush(queue,(now+1 if now+1<base+s.delay else s.depart,index))
                    continue
            s.breath.advance(cell(a),now,base+s.delay)
            posture = s.breath.changes[-1][1]
            if s.breath.down is not None:
                breathing.stop(s,events,unit)
                # Reserve the fallen person's cell when replanning around them.
                fallen = min((cell(s.last_node),cell(a)),
                             key=lambda n:(points[n]-s.path[-1]).length_squared)
                result.lookup[tuple(s.path[-1])] = fallen
                rescue.release(s,base+max(0.,s.breath.down))
                rescue.fallen(s,fallen)
                traffic.active.pop(index,None)
                revision += 1
                for other in states:
                    if other.meet is s:
                        other.meet = None
                        other.route = []
                    if other.partner == s.actor:
                        other.supported = False
                        result.partners.pop(other.actor,None)
                result.partners.pop(s.actor,None)
                continue
        if s.carrying:
            rescue.follow(s,now-base)
        haze = dynamics.obscurity(result,cell(a),now) if nav else 0.
        if nav:
            # Relative cumulative exposure includes reaction time, queues and pauses.
            mid = (s.last_time+now)*.5
            s.exposure += (now-s.last_time)*.5*(
                dynamics.obscurity(result,cell(s.last_node),mid)+dynamics.obscurity(result,cell(a),mid))
        s.last_time,s.last_node = now,a
        frame = fds.index(now) if fds else -1
        blocked = (fds and any(not fds.pace(n,frame) for n in s.route)) or any(cell(n) in result.debris for n in s.route)
        changed = fds and fds.needs_search(s.route,s.fds_frame,frame)
        if s.helper and s.helper.meet and now < base+s.delay+15:
            traffic.hold(a,now,now+.5,index)
            s.path.append(points[a])
            s.costs.append(s.costs[-1]+.5*s.speed/unit)
            heappush(queue,(now+.5,index))
            continue
        if s.meet:
            if a==s.meet.node or (nav and a[0]==s.meet.node[0]
                    and (points[a]-points[s.meet.node]).length*unit <= .75
                    and nav.clear(points[a],points[s.meet.node])):
                s.route = []
                s.meet.supported = True
                s.supported = True
                s.meet = None
            elif blocked or not s.route or any(result.burning(cell(n),now) for n in s.route) or now>base+s.delay+15:
                result.partners.pop(s.actor,None)
                result.partners.pop(s.meet.actor,None)
                s.meet = None
                s.route = []
        if s.pending is not None:
            manual.append((now,s.pending))
            smoke,result.fire,result.cleared,result.sprinkler_times,result.watered=solve()
            result.smoke=smoke
            result.detectors={o.name:smoke.get(floor_node(o)) for o in markers if o.evacplan_marker.kind=="DETECTOR"}
            event = events[s.actor]
            event["cells"].update(s.pending)
            event["finish"] = now-base
            if "charges" in event and len(event["actions"]) >= event["charges"]:
                event["drop"] = now-base
                s.held = None
            s.pending=None
            heappush(queue, (now, -1))
        for group in goals:
            if a in group and (not s.job or s.carrying):
                s.destination=group[a]
                break
        if s.destination:
            rescue.release(s,now,delivered=True)
            continue
        was_carrying = s.carrying
        route_closed = s.job and (blocked or any(cell(n) in closed for n in s.route))
        lift = rescue.update(s,now,route_closed)
        if lift:
            traffic.hold(a,now,now+lift,index)
            s.path.append(points[a])
            s.costs.append(s.costs[-1]+lift*s.speed/unit)
            heappush(queue,(now+lift,index))
            continue
        if s.carrying and not was_carrying:
            revision += 1
            heappush(queue,(now,-1))
            if a in assembly:
                s.destination=assembly[a]
                rescue.release(s,now,delivered=True)
                continue
        approaching_patient = s.job and not s.carrying
        width = s.job.width if s.carrying else 0.
        route_speed = s.speed*.62 if s.carrying else s.speed
        visibility = fds.readings(a,now)[1] if fds else None
        smoky = visibility<15 if visibility is not None else smoke.get(cell(a),float("inf"))<=now
        ahead = max((dynamics.obscurity(result,cell(n),now) for n in s.route[:6]),
                    default=haze) if nav else 0.
        if s.stress>=.55 and smoky and s.actor not in result.confusion:
            pause = 2*s.stress
            traffic.hold(a,now,now+pause,index)
            result.confusion[s.actor] = (now-base,now-base+pause)
            s.path.append(points[a])
            s.costs.append(s.costs[-1]+pause*s.speed/unit)
            heappush(queue,(now+pause,index))
            continue
        # Abandon a detour for equipment as soon as a teammate opens a route.
        if not approaching_patient and (not s.route or blocked or ((changed or s.revision != revision) and not s.meet)
                or (s.tool is not None and s.tool not in equipment)
                or (nav and ahead > s.haze+.28 and not s.meet)
                or any(result.burning(cell(n),now) for n in s.route)):
            s.haze = ahead
            s.revision = revision
            s.fds_frame = frame
            old_route = s.route
            s.route=[]
            s.tool=None
            s.approaching = False
            for group in goals:
                path=search(a,group,now,route_speed,True,width=width) if detailed or nav or s.carrying else []
                if not path:
                    path=search(a,group,now,route_speed,width=width)
                if path:
                    s.route=path[1:]
                    if s.held and s.held.evacplan_marker.kind == "FIRE_HOSE":
                        events[s.actor]["release"] = now-base
                        s.held = None
                    break
            if not s.route and not s.carrying and not s.held and equipment and (
                    s.actor not in events or "drop" in events[s.actor]):
                candidates = set(equipment)
                while candidates:
                    path = search(a,candidates,now,s.speed,forecast=True)
                    if not path:
                        break
                    node = path[-1]
                    tool = next((item for item in equipment[node]
                                 if operating_path(node,item,now,s.speed)), None)
                    if tool is None:
                        candidates.remove(node)
                        continue
                    if a != node:
                        s.tool = node
                        s.route = path[1:]
                        break
                    s.held = tool
                    s.deployed = 0.0
                    equipment[a].remove(tool)
                    if not equipment[a]:
                        del equipment[a]
                    events[s.actor] = dict(tool=tool.name, pickup=now-base, finish=float("inf"),
                                           cells=set(), actions=[], targets=[],previous=events.get(s.actor))
                    if tool.evacplan_marker.kind == "EXTINGUISHER":
                        events[s.actor]["charges"] = charges_left(scene, tool)
                    break
            if not s.route and s.held:
                event = events[s.actor]
                portable = "charges" in event
                plan = operating_path(a,s.held,now,s.speed,s.deployed)
                if plan:
                    approach, reach, section = plan
                    if nav and len(approach)>2:
                        # The dry run identifies the fire front. Walk to the
                        # operating position on a real, passable route.
                        shortcut = search(a,{approach[-1]},now,s.speed,True)
                        def metres(path):
                            return sum((points[x]-points[y]).length*unit
                                       for x,y in zip(path,path[1:]))
                        if shortcut and (portable or metres(shortcut)<=metres(approach)+1e-5):
                            approach=shortcut
                    s.route = approach[1:]
                    s.approaching = bool(s.route)
                    if not s.route:
                        s.pending = burning_area(a,section,reach,now,portable)
                        events[s.actor]["actions"].append((now-base, now-base+2))
                        event["targets"].append(points[section[0]].copy())
                        s.path.append(points[a])
                        s.costs.append(s.costs[-1]+2*s.speed/unit)
                        traffic.hold(a,now,now+2,index)
                        heappush(queue,(now+2,index))
            if not s.route and not s.carrying and not s.held and not s.staged:
                s.route = staging_path(a,now,s.speed)
                s.staged = bool(s.route)
            if changed and old_route and s.route and old_route != s.route:
                fds.turns.setdefault(s.actor,[]).append(now-base)
            if not s.route:
                if s.pending is None:
                    waiting.add(index)
                continue
        b=s.route[0]
        if doors and advanced.open_near(result,doors,gates,points[a],points[b],now,unit):
            smoke,result.fire,result.cleared,result.sprinkler_times,result.watered=solve()
            result.smoke=smoke
            result.detectors={o.name:smoke.get(floor_node(o)) for o in markers if o.evacplan_marker.kind=="DETECTOR"}
            revision+=1
            traffic.hold(a,now,now+.5,index)
            s.path.append(points[a])
            s.costs.append(s.costs[-1]+.5*s.speed/unit)
            heappush(queue,(now+.5,index))
            continue
        def duration(target):
            dt = travel(a,target,s.speed)
            if cfg.extended:
                dt *= (1+s.load)*(1.65 if s.actor in result.injuries else 1)
            if s.carrying:
                dt /= .62
            if detailed:
                fatigue = min(.4,s.metres*.003)
                pace = (1-fatigue)*(1+.4*s.stress)
                if smoky and visibility is None and not nav and not s.breath:
                    pace *= .8-.26*s.stress
                if getattr(s,"supported",False):
                    pace *= 1.25 if s.role=="LIMITED" else .65
                dt /= pace
                if cfg.crowd_physics:
                    dt=traffic.pace_time(a,target,now,dt,index)
            if nav:
                # Teaching response, separate from the measured FED report.
                dt *= 1 + .35*s.exposure/(s.exposure+35)
                if visibility is None and not s.breath:
                    dt /= 1-.45*haze
            if s.breath:
                # Do not multiply the visibility penalty twice.
                pace = (1.,.75,.48)[posture]
                if visibility is None:
                    pace = min(pace,1-.45*dynamics.obscurity(result,cell(a),now))
                elif fds:
                    pace = min(1.,pace/max(.18,fds.motion(a,target,frame)))
                dt /= pace
            if not fds:
                return dt,None,False
            actual,cutoff = fds.traversal(a,target,now,dt)
            return actual,cutoff,actual>dt*1.001
        dt,cutoff,slow=duration(b)
        if cutoff is not None or result.burning(cell(b),now+dt):
            if approaching_patient:
                rescue.release(s,now)
                heappush(queue,(now,index))
                continue
            path=next((p for g in goals if (p:=search(a,g,now,route_speed,True,avoid={cell(b)},width=width))),[])
            if path:
                if cutoff is not None:
                    fds.turns.setdefault(s.actor,[]).append(now-base)
                s.route=path[1:]
                s.tool=None
                s.approaching = False
                b=s.route[0]
                dt,cutoff,slow=duration(b)
            if cutoff is not None or result.burning(cell(b),now+dt):
                s.route = []
                # Stay at the last node and replan as soon as the link closes.
                wake = max(now+.001,cutoff if cutoff is not None else result.fire[cell(b)])
                traffic.hold(a,now,wake,index)
                s.path.append(points[a])
                s.costs.append(s.costs[-1]+(wake-now)*s.speed/unit)
                heappush(queue,(wake,index))
                continue
        if detailed or nav:
            delay = traffic.wait(a,b,now,dt,index)
            if (delay > .001 and s.waited > .45 and not approaching_patient and not s.held and s.tool is None and not s.meet
                    and (not nav or (now>=s.next_detour and ((a[0]>=0 and b[0]>=0) or s.waited>3)))):
                s.next_detour=now+1.5
                detour = next((p for g in goals if (p:=search(a,g,now,route_speed,True,avoid={cell(b)},width=width))),[])
                if len(detour)>1 and (len(detour)<=len(s.route)+3 or s.waited>3):
                    alt,cutoff,alt_slow=duration(detour[1])
                    if (cutoff is None and not result.burning(cell(detour[1]),now+alt)
                            and traffic.wait(a,detour[1],now,alt,index)<.001):
                        s.route = detour[1:]
                        b = s.route[0]
                        dt = alt
                        slow = alt_slow
                        delay = 0.
            if delay>.001:
                if nav:
                    delay=min(delay,.5)
                    if s.waited>30:
                        # A reservation at a stair landing can expire without a
                        # fire event. Replan on the next tick before giving up.
                        s.waited=0.
                        if approaching_patient:
                            rescue.release(s,now)
                            heappush(queue,(now,index))
                            continue
                        if s.queue_replans>=2:
                            waiting.add(index)
                            continue
                        s.queue_replans+=1
                        s.route=[]
                traffic.hold(a,now,now+delay,index)
                s.waited += delay
                result.queues[s.actor] = result.queues.get(s.actor,0.)+delay
                s.path.append(points[a])
                s.costs.append(s.costs[-1]+delay*s.speed/unit)
                heappush(queue,(now+delay,index))
                continue
            traffic.occupy(a,b,now,dt,index,(a,b) in stair_speed)
            s.metres += (points[b]-points[a]).length*unit
            s.waited = 0.
            s.queue_replans=0
        if slow:
            fds.slow.add(s.actor)
        s.route.pop(0)
        if s.held:
            s.deployed += (points[b]-points[a]).length*unit
        s.node=b
        s.path.append(points[b])
        s.costs.append(s.costs[-1]+dt*s.speed/unit)
        heappush(queue,(now+dt,index))
    if slabs:
        advanced.collapse(result,slabs,max(result.fire.values(),default=base)+max(r[0] for r in slabs.values()),closed)
    routes=[(s.path,s.costs,s.speed/unit,s.delay,s.height,s.actor,s.destination,1) for s in states]
    return routes, exits, len(states), (result,grid_points,unit)
