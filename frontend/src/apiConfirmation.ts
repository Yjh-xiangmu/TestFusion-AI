import { inject, onBeforeUnmount, provide, shallowRef, type InjectionKey } from 'vue'

type Confirmation = (message: string, title?: string) => Promise<boolean>
const key: InjectionKey<Confirmation> = Symbol('API workbench confirmation')

export function provideApiConfirmation() {
  const current = shallowRef<{ message: string; title: string }>()
  let finish: ((accepted: boolean) => void) | undefined

  function answer(accepted: boolean) {
    const resolve = finish
    finish = undefined
    current.value = undefined
    resolve?.(accepted)
  }

  const confirm: Confirmation = (message, title = '确认操作') => new Promise(resolve => {
    if (finish) answer(false)
    finish = resolve
    current.value = { message, title }
  })

  provide(key, confirm)
  onBeforeUnmount(() => answer(false))
  return { current, answer, confirm }
}

export function useApiConfirmation() {
  const confirm = inject(key)
  if (!confirm) throw new Error('接口工作台确认对话框不可用。')
  return confirm
}
