import { ref } from 'vue'

// Keep the inspector independent of automatic journal selection and background refreshes.
export function useFlow() {
  const flow = ref(null)
  function openFlow(id) {
    flow.value = { id }
  }

  async function traceSubmission(body, submit) {
    flow.value = { started: new Date().toISOString(), body: { ...body } }
    const run = flow.value
    try {
      const response = await submit()
      run.id = response.data.id
      run.status = response.status
      return response
    } catch (error) {
      run.id = error.data?.operation_id
      run.failure = { message: error.message, status_code: error.status, request_id: error.requestId,
        code: error.data?.code, created: new Date().toISOString() }
      throw error
    }
  }
  return { flow, openFlow, traceSubmission }
}
