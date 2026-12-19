import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { loadSession, session } from './api'
import App from './App.vue'
import './style.css'

const page = (path, name, title, view, meta = {}) => ({
  path, name, component: view, meta: { title, ...meta },
})

const router = createRouter({
  history: createWebHistory(),
  routes: [
    page('/login/', 'login', 'Вход', () => import('./views/LoginView.vue'), { public: true }),
    page('/', 'panel', 'Платежи', () => import('./views/PanelView.vue')),
    page('/profile/', 'profile', 'Профиль', () => import('./views/ProfileView.vue')),
    page('/statistics/', 'statistics', 'Статистика', () => import('./views/StatisticsView.vue')),
    page('/topups/', 'topups', 'Пополнения', () => import('./views/TopUpsView.vue'), { buyer: true }),
    page('/topups/lab/', 'topupLab', 'Тестирование пополнений', () => import('./views/TopUpsView.vue'), { lab: true }),
    page('/payments/:paymentId/diagnostics/', 'diagnostics', 'Диагностика платежа',
      () => import('./views/DiagnosticsView.vue'), { admin: true }),
    page('/:pathMatch(.*)*', 'missing', 'Страница не найдена', () => import('./views/ErrorView.vue'), { public: true }),
    page('/forbidden/', 'forbidden', 'Доступ запрещён', () => import('./views/ErrorView.vue'), { public: true }),
    page('/unavailable/', 'unavailable', 'Сервис временно недоступен', () => import('./views/ErrorView.vue'), { public: true }),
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
  const buyer = !user.administrator && user.account?.role === 'buyer'
  if ((to.meta.admin && !user.administrator) || (to.meta.buyer && !buyer) ||
      (to.meta.lab && !buyer && !user.administrator)) {
    return { name: 'forbidden' }
  }
})

router.afterEach(to => {
  document.title = to.meta.title + ' · Payments Lab'
})

createApp(App).use(router).mount('#app')
