<script setup>
import { useRoute } from 'vue-router'
import { common } from '../messages/common'

const route = useRoute()
</script>

<template>
  <h1>{{ route.meta.title }}</h1>
  <a v-if="route.name === 'unavailable'" href="/">{{ common.retry }}</a>
  <RouterLink v-else to="/">{{ common.payments }}</RouterLink>
</template>
