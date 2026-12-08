<script setup>
import { useRoute } from 'vue-router'

const route = useRoute()
</script>

<template>
  <h1>{{ route.meta.title }}</h1>
  <a v-if="route.name === 'unavailable'" href="/">Повторить</a>
  <RouterLink v-else to="/">К платежам</RouterLink>
</template>
