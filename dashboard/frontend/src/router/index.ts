import { createRouter, createWebHashHistory } from 'vue-router'
import OverviewView from '../views/OverviewView.vue'
import JobsView from '../views/JobsView.vue'
import CompaniesView from '../views/CompaniesView.vue'
import ApplicationsView from '../views/ApplicationsView.vue'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', component: OverviewView },
    { path: '/jobs', component: JobsView },
    { path: '/companies', component: CompaniesView },
    { path: '/applications', component: ApplicationsView },
  ],
})

export default router
