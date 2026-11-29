import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { account, describeError, refreshAccount } from './session'

export function useSessionGate(home: string) {
  const route = useRoute()
  const router = useRouter()
  const checking = ref(true)
  const failure = ref('')
  let validation = 0

  async function verify() {
    const current = ++validation
    if (!account.value) checking.value = true
    failure.value = ''
    try {
      const user = await refreshAccount()
      if (current !== validation) return
      if (user && route.meta.public) {
        await router.replace(home)
      } else if (!user && !route.meta.public) {
        await router.replace('/login')
      }
    } catch (error) {
      if (current === validation) failure.value = describeError(error)
    } finally {
      if (current === validation) checking.value = false
    }
  }

  watch(() => route.path, verify, { immediate: true })
  return { checking, failure, verify }
}
