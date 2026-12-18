import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { CHAT_NOTIFY_INTERVAL_MS, useChatNotifier } from './chatNotifier.js'

const response = (data) => ({ ok: true, status: 200, json: async () => data })

beforeEach(() => {
  window.localStorage.clear()
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

function harness(name) {
  const account = ref({ id: 'a' })
  const route = ref(name)
  let api
  const wrapper = mount(defineComponent({
    setup() {
      api = useChatNotifier(account, () => route.value)
      return () => h('span', api.state.value || '')
    },
  }))
  return { wrapper, route, unread: () => api.unread.value, state: () => api.state.value }
}

test('shows the dot when a pending question is answered outside the chat, clears it in the chat', async () => {
  window.localStorage.setItem('trainer-coach-seen-at', '2026-12-18T08:00:00.000Z')
  let status = 'queued'
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
    response({ jobs: [{ id: 'j1', status, updated_at: '2026-12-18T08:05:00Z' }] }))
  const { wrapper, route, unread, state } = harness('dashboard')
  await flushPromises()
  expect(unread()).toBe(false)
  expect(state()).toBe('pending')
  status = 'completed'
  await vi.advanceTimersByTimeAsync(CHAT_NOTIFY_INTERVAL_MS)
  await flushPromises()
  expect(unread()).toBe(true)
  expect(state()).toBe('unread')
  const calls = fetch.mock.calls.length
  await vi.advanceTimersByTimeAsync(CHAT_NOTIFY_INTERVAL_MS * 2)
  expect(fetch.mock.calls.length).toBe(calls) // nothing pending: no more polling
  route.value = 'chat'
  await nextTick()
  expect(unread()).toBe(false)
  wrapper.unmount()
})

test('answers already seen in the chat do not light the dot', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
    response({ jobs: [{ id: 'j1', status: 'completed', updated_at: '2020-01-01T00:00:00Z' }] }))
  const { wrapper, unread } = harness('plan')
  await flushPromises()
  expect(unread()).toBe(false)
  wrapper.unmount()
})

test('backend timestamps with a space and no zone still light the dot', async () => {
  window.localStorage.setItem('trainer-coach-seen-at', '2026-12-18T08:00:00.000Z')
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
    response({ jobs: [{ id: 'j1', status: 'completed', updated_at: '2026-12-18 08:05:00.123456' }] }))
  const { wrapper, state } = harness('wellness')
  await flushPromises()
  expect(state()).toBe('unread')
  wrapper.unmount()
})

test('asking in the chat and leaving shows the spinner until the answer arrives', async () => {
  let status = 'processing'
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
    response({ jobs: [{ id: 'j1', status, updated_at: new Date(Date.now() + 60000).toISOString() }] }))
  const { wrapper, route, state } = harness('chat')
  await flushPromises()
  expect(state()).toBe(null)
  route.value = 'wellness'
  await nextTick()
  await flushPromises()
  expect(state()).toBe('pending')
  status = 'completed'
  await vi.advanceTimersByTimeAsync(CHAT_NOTIFY_INTERVAL_MS)
  await flushPromises()
  expect(state()).toBe('unread')
  wrapper.unmount()
})
