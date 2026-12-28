import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { loadSession, session } from './api'
import { Role } from './codes'
import { common, titles } from './messages/common'
import App from './App.vue'
import './style.css'

const page = (path, name, view, meta = {}) => ({
  path, name, component: view, meta: { title: titles[name], ...meta },
})

const router = createRouter({
  history: createWebHistory(),
  routes: [
    page('/login/', 'login', () => import('./views/LoginView.vue'), { public: true }),
    page('/', 'panel', () => import('./views/PanelView.vue')),
    page('/monitor/', 'monitor', () => import('./views/MonitorView.vue')),
    page('/monitor/topups/', 'topupMonitor', () => import('./views/MonitorView.vue'), { lab: true }),
    page('/profile/', 'profile', () => import('./views/ProfileView.vue')),
    page('/merchant-accounts/', 'merchantAccounts', () => import('./views/MerchantAccountsView.vue'), { admin: true }),
    page('/statistics/', 'statistics', () => import('./views/StatisticsView.vue')),
    page('/topups/', 'topups', () => import('./views/TopUpsView.vue'), { buyer: true }),
    page('/topups/lab/', 'topupLab', () => import('./views/TopUpsView.vue'), { lab: true }),
    page('/payments/:paymentId/diagnostics/', 'diagnostics',
      () => import('./views/DiagnosticsView.vue'), { admin: true }),
    page('/:pathMatch(.*)*', 'missing', () => import('./views/ErrorView.vue'), { public: true }),
    page('/forbidden/', 'forbidden', () => import('./views/ErrorView.vue'), { public: true }),
    page('/unavailable/', 'unavailable', () => import('./views/ErrorView.vue'), { public: true }),
  ],
  scrollBehavior(to, from, savedPosition) {
    return savedPosition || (to.path !== from.path ? { top: 0 } : undefined)
  },
})

router.beforeEach(async to => {
  try {
    if (!session.value) await loadSession()
  } catch {
    if (to.name !== 'unavailable') {
      return { name: 'unavailable', query: { next: to.fullPath } }
    }
  }
  if (to.meta.public) return
  const user = session.value
  if (!user?.authenticated) return { name: 'login', query: { next: to.fullPath } }
  const buyer = !user.administrator && user.account?.role === Role.BUYER
  if ((to.meta.admin && !user.administrator) || (to.meta.buyer && !buyer) ||
      (to.meta.lab && !buyer && !user.administrator)) {
    return { name: 'forbidden' }
  }
})

router.afterEach(to => {
  document.title = to.meta.title + ' · ' + common.app
})

createApp(App).use(router).mount('#app')
