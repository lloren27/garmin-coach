// Side-view line figure for the exercise technique cards (Stage 7). Own drawings, no third-party images.
//
// A pose gives absolute angles in degrees. Limbs: 0 points straight down, 90 forward (+x, the way the
// figure faces), -90 backwards, 180 up. Torso: 0 upright, 90 leaning fully forward, -90 lying back.
// pose = { torso, head?, arms: [[upper, fore], [upper, fore]], legs: [[thigh, shin], [thigh, shin]],
//          foot?: [deg, deg], air?: px, props?: [...] }   (index 0 = near side, 1 = far side)

export const VIEW = { w: 200, h: 240, ground: 226 }
const FAR_SHIFT = [-5, -2]  // the far limbs sit slightly behind, so arms and legs read in a side view
const L = { torso: 50, neck: 7, head: 9, upper: 27, fore: 25, thigh: 39, shin: 37, foot: 11 }

const rad = (deg) => (deg * Math.PI) / 180
const limb = (from, deg, length) => [from[0] + Math.sin(rad(deg)) * length, from[1] + Math.cos(rad(deg)) * length]
const up = (from, deg, length) => [from[0] + Math.sin(rad(deg)) * length, from[1] - Math.cos(rad(deg)) * length]

export function skeleton(pose) {
  const hip = [0, 0]
  const shoulder = up(hip, pose.torso, L.torso)
  const neck = up(shoulder, pose.head ?? pose.torso, L.neck)
  const head = up(neck, pose.head ?? pose.torso, L.head)
  const side = (i) => {
    const [upper, fore] = pose.arms[i]
    const [thigh, shin] = pose.legs[i]
    const elbow = limb(shoulder, upper, L.upper)
    const hand = limb(elbow, fore, L.fore)
    const knee = limb(hip, thigh, L.thigh)
    const ankle = limb(knee, shin, L.shin)
    const toe = limb(ankle, pose.foot?.[i] ?? shin + 90, L.foot)
    return { elbow, hand, knee, ankle, toe }
  }
  return { hip, shoulder, neck, head, near: side(0), far: side(1) }
}

function points(s) {
  return [s.hip, s.shoulder, [s.head[0], s.head[1] + L.head], ...['near', 'far'].flatMap((k) => Object.values(s[k]))]
}

// Place the figure so that its lowest point (or the prop it stands on) touches the ground, centred.
export function layout(pose) {
  const s = skeleton(pose)
  const all = points(s)
  const xs = all.map((p) => p[0])
  const ys = all.map((p) => p[1])
  const lift = pose.lift ?? 0  // standing on a box or bench: the lowest point rests this high
  const dx = VIEW.w / 2 - (Math.min(...xs) + Math.max(...xs)) / 2 + (pose.dx ?? 0)
  const dy = VIEW.ground - lift - (pose.air ?? 0) - Math.max(...ys)
  const move = (p) => [round(p[0] + dx), round(p[1] + dy)]
  const out = { hip: move(s.hip), shoulder: move(s.shoulder), neck: move(s.neck), head: move(s.head) }
  for (const key of ['near', 'far']) {
    const shift = key === 'far' && !pose.flat ? FAR_SHIFT : [0, 0]
    out[key] = Object.fromEntries(Object.entries(s[key]).map(([name, p]) => [name, move([p[0] + shift[0], p[1] + shift[1]])]))
  }
  out.farRoot = pose.flat ? { hip: out.hip, shoulder: out.shoulder }
    : { hip: [out.hip[0] + FAR_SHIFT[0], out.hip[1] + FAR_SHIFT[1]], shoulder: [out.shoulder[0] + FAR_SHIFT[0], out.shoulder[1] + FAR_SHIFT[1]] }
  out.headRadius = L.head
  out.air = pose.air ?? 0
  out.props = (pose.props || []).map((prop) => resolveProp(prop, out))
  return out
}

const round = (value) => Math.round(value * 10) / 10

function anchor(name, body) {
  if (Array.isArray(name)) return name
  const map = {
    hand: body.near.hand, handFar: body.far.hand, shoulder: body.shoulder, hip: body.hip,
    knee: body.near.knee, kneeFar: body.far.knee, ankle: body.near.ankle, ankleFar: body.far.ankle,
    toe: body.near.toe, toeFar: body.far.toe, head: body.head,
  }
  if (name === 'hands') return [(body.near.hand[0] + body.far.hand[0]) / 2, (body.near.hand[1] + body.far.hand[1]) / 2]
  return map[name] || [0, 0]
}

function resolveProp(prop, body) {
  const at = prop.at ? anchor(prop.at, body) : null
  if (prop.type === 'box' || prop.type === 'bench' || prop.type === 'seat') {
    // x is relative to the named anchor (or absolute), the top sits at height h above the ground
    const base = prop.under ? anchor(prop.under, body)[0] : VIEW.w / 2
    const y = prop.topAt ? anchor(prop.topAt, body)[1] + (prop.offset ?? 0) : VIEW.ground - prop.h
    return { ...prop, x: round(base + (prop.x ?? 0)), y: round(y) }
  }
  if (prop.type === 'band' || prop.type === 'cable') {
    const from = anchor(prop.from, body)
    const to = prop.toX != null ? [prop.toX, from[1] + (prop.dy ?? 0)]
      : prop.toY != null ? [from[0] + (prop.dx ?? 0), prop.toY] : anchor(prop.to, body)
    return { ...prop, from, to }
  }
  return { ...prop, at }
}
