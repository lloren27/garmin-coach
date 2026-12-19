import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from 'vitest'
import { GUIDE } from './exerciseGuide.js'
import { VIEW, layout } from './exerciseFigure.js'

const library = readFileSync(resolve(__dirname, '../../bot/app/planning/strength.py'), 'utf8')
const ids = [...library.matchAll(/^ {4}E\("([a-z_]+)"/gm)].map((m) => m[1])

test('every exercise of the strength library has a technique card', () => {
  expect(ids.length).toBeGreaterThan(20)
  expect(ids.filter((id) => !GUIDE[id])).toEqual([])
})

test('each card has two drawings inside the frame, three keys and a mistake', () => {
  for (const [id, guide] of Object.entries(GUIDE)) {
    expect(guide.keys, id).toHaveLength(3)
    expect(guide.mistake, id).toBeTruthy()
    for (const pose of [guide.start, guide.end]) {
      const body = layout(pose)
      const pts = [body.head, body.hip, body.shoulder, ...Object.values(body.near), ...Object.values(body.far)]
      for (const [x, y] of pts) {
        expect(x, id).toBeGreaterThanOrEqual(0); expect(x, id).toBeLessThanOrEqual(VIEW.w)
        expect(y, id).toBeGreaterThanOrEqual(0); expect(y, id).toBeLessThanOrEqual(VIEW.ground + 0.5)
      }
    }
  }
})
