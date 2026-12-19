import { onScopeDispose, ref } from 'vue'

export function usePolling(load) {
  const error = ref('')
  let controller
  let timer
  let scheduled
  let busy

  function stop() {
    clearTimeout(timer)
    controller?.abort()
  }

  async function run(active) {
    if (active.signal.aborted || busy === active) return
    busy = active
    error.value = ''
    let delay = 2000
    try {
      await load(active.signal)
    } catch (failure) {
      if (!active.signal.aborted) {
        error.value = failure.message
        delay = Math.max(delay, (failure.retryAfter || 0) * 1000)
      }
    } finally {
      if (busy === active) busy = undefined
      if (!active.signal.aborted) {
        scheduled = Date.now() + delay
        timer = setTimeout(() => run(active), delay)
      }
    }
  }

  function restart() {
    stop()
    controller = new AbortController()
    void run(controller)
  }

  function refresh() {
    if (controller && busy !== controller && (!error.value || Date.now() >= scheduled)) {
      clearTimeout(timer)
      void run(controller)
    }
  }

  onScopeDispose(stop)
  return { error, restart, refresh }
}
