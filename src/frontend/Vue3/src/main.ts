import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import './assets/styles.css'

import App from './App.vue'
import router from './router'
import { setUnauthorizedHandler } from './api/client'
import { useAuthStore } from './stores/auth'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)
app.use(router)
app.use(ElementPlus, { locale: zhCn })

// Phase 7.3: an expired / revoked token ends the session exactly once.
// Registered here (not inside client.ts) so `api/*` never imports the router
// or Pinia, and so `EAE_AUTH_MODE=off` installs a handler that never fires.
setUnauthorizedHandler(() => {
  const auth = useAuthStore(pinia)
  auth.handleUnauthorized()
  const current = router.currentRoute.value
  if (current.name !== 'login') {
    void router.replace({
      name: 'login',
      query: { redirect: current.fullPath },
    })
  }
})

app.mount('#app')
