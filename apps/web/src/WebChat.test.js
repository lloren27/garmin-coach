import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import WebChat from './WebChat.vue'

const response = (status, data) => ({
  ok: status >= 200 && status < 300,
  status,
  json: async () => data,
})

const account = { csrf_token: 'csrf-token' }
const updatedAt = '2026-12-09T18:00:00+00:00'
const queuedJob = {
  id: 'job-1',
  status: 'queued',
  text: '¿Cómo va mi semana?',
  created_at: updatedAt,
  updated_at: updatedAt,
  expires_at: '2026-12-10T18:00:00+00:00',
}

beforeEach(() => {
  vi.useFakeTimers()
  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  delete document.hidden
})

test('restores persisted jobs when the chat mounts after a page reload', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    response(200, { jobs: [queuedJob], since: updatedAt }),
  )
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  expect(fetch).toHaveBeenCalledWith('/api/web/chat/jobs', expect.objectContaining({ credentials: 'same-origin' }))
  expect(wrapper.text()).toContain('¿Cómo va mi semana?')
  expect(wrapper.text()).toContain('En cola')
  wrapper.unmount()
})

test('polls incrementally with the since cursor returned by the API', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, { jobs: [queuedJob], since: updatedAt }))
    .mockResolvedValue(response(200, {
      jobs: [{ ...queuedJob, status: 'processing', updated_at: '2026-12-09T18:00:02+00:00' }],
      since: '2026-12-09T18:00:02+00:00',
    }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()

  const pollUrl = new URL(fetch.mock.calls[1][0], 'https://coach.example')
  expect(pollUrl.pathname).toBe('/api/web/chat/jobs')
  expect(pollUrl.searchParams.get('since')).toBe(updatedAt)
  expect(wrapper.text()).toContain('El coach está pensando')
  wrapper.unmount()
})

test('increases the retry delay after consecutive polling failures', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockRejectedValueOnce(new Error('offline'))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue(response(200, { jobs: [], since: null }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(2)

  await vi.advanceTimersByTimeAsync(1999)
  expect(fetch).toHaveBeenCalledTimes(2)
  await vi.advanceTimersByTimeAsync(1)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(3)
  wrapper.unmount()
})

test('backs off after successful polls with no new jobs', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, { jobs: [queuedJob], since: updatedAt }))
    .mockResolvedValue(response(200, { jobs: [], since: updatedAt }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(2)

  await vi.advanceTimersByTimeAsync(1999)
  expect(fetch).toHaveBeenCalledTimes(2)
  await vi.advanceTimersByTimeAsync(1)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(3)
  wrapper.unmount()
})

test('pauses polling while the document is hidden and resumes when visible', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    response(200, { jobs: [queuedJob], since: updatedAt }),
  )
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(2)

  Object.defineProperty(document, 'hidden', { configurable: true, value: true })
  document.dispatchEvent(new Event('visibilitychange'))
  await vi.advanceTimersByTimeAsync(5000)
  expect(fetch).toHaveBeenCalledTimes(2)

  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(3)
  wrapper.unmount()
})

test('renders user and coach text as escaped plain text', async () => {
  const hostileText = '<img src=x onerror=alert(1)>'
  const completedJob = {
    ...queuedJob,
    status: 'completed',
    text: hostileText,
    answer: `Respuesta literal: ${hostileText}`,
  }
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    response(200, { jobs: [completedJob], since: updatedAt }),
  )
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  expect(wrapper.text()).toContain(hostileText)
  expect(wrapper.text()).toContain(`Respuesta literal: ${hostileText}`)
  expect(wrapper.find('img').exists()).toBe(false)
  expect(fetch).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

test('submits a question with CSRF and an idempotency key', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, { jobs: [], since: null }))
    .mockResolvedValueOnce(response(202, queuedJob))
    .mockResolvedValue(response(200, { jobs: [queuedJob], since: updatedAt }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await wrapper.get('#chat-question').setValue('  ¿Qué debería entrenar?  ')
  await wrapper.get('.chat-composer').trigger('submit')
  await flushPromises()

  const [url, options] = fetch.mock.calls[1]
  expect(url).toBe('/api/web/chat/jobs')
  expect(options.method).toBe('POST')
  expect(options.headers['X-CSRF-Token']).toBe(account.csrf_token)
  expect(options.headers['Idempotency-Key']).toBeTruthy()
  expect(JSON.parse(options.body)).toEqual({ text: '¿Qué debería entrenar?' })
  expect(wrapper.get('#chat-question').element.value).toBe('')

  await vi.advanceTimersByTimeAsync(1000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(3)
  wrapper.unmount()
})

test('loads and labels the factual view for a long-running job', async () => {
  const oldJob = {
    ...queuedJob,
    status: 'processing',
    created_at: new Date(Date.now() - 151000).toISOString(),
  }
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, { jobs: [oldJob], since: updatedAt }))
    .mockResolvedValueOnce(response(200, {
      kind: 'factual',
      label: 'Datos actuales; no son una respuesta del coach',
      content: 'Último entrenamiento: carrera.',
    }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  await wrapper.get('.factual-control button').trigger('click')
  await flushPromises()

  expect(fetch.mock.calls[1][0]).toBe('/api/web/chat/jobs/job-1/factual')
  expect(wrapper.text()).toContain('no son una respuesta del coach')
  expect(wrapper.text()).toContain('Último entrenamiento: carrera.')
  wrapper.unmount()
})
test('shows the newest question first', async () => {
  const olderJob = { ...queuedJob, id: 'job-old', status: 'completed', text: 'Pregunta antigua', answer: 'Vale' }
  const newerJob = {
    ...queuedJob,
    id: 'job-new',
    status: 'completed',
    text: 'Pregunta nueva',
    answer: 'Ok',
    created_at: '2026-12-09T19:00:00+00:00',
  }
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    response(200, { jobs: [olderJob, newerJob], since: updatedAt }),
  )
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  const items = wrapper.findAll('.chat-item')
  expect(items[0].text()).toContain('Pregunta nueva')
  expect(items[1].text()).toContain('Pregunta antigua')
  wrapper.unmount()
})

test('shows a thinking indicator with elapsed time while the answer is pending', async () => {
  vi.setSystemTime(new Date('2026-12-09T18:00:05+00:00'))
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    response(200, { jobs: [{ ...queuedJob, status: 'processing' }], since: updatedAt }),
  )
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  expect(wrapper.find('.chat-pending').exists()).toBe(true)
  expect(wrapper.text()).toContain('El coach está pensando')
  expect(wrapper.text()).toContain('5 s')

  await vi.advanceTimersByTimeAsync(3000)
  await flushPromises()
  expect(wrapper.text()).toContain('8 s')
  wrapper.unmount()
})

test('keeps polling at least every 3 seconds while a question is pending', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, { jobs: [queuedJob], since: updatedAt }))
    .mockResolvedValue(response(200, { jobs: [], since: updatedAt }))
  const wrapper = mount(WebChat, { props: { account } })
  await flushPromises()

  // Quiet polls back off 1s, 2s, then cap at 3s instead of growing to 4s, 8s...
  await vi.advanceTimersByTimeAsync(1000 + 2000 + 3000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(4)
  await vi.advanceTimersByTimeAsync(3000)
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(5)
  wrapper.unmount()
})
