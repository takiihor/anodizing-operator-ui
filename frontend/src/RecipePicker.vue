<script setup lang="ts">
import type { Command, RecipeSummary } from './types'

const props = defineProps<{
  selected: string
  recipes: RecipeSummary[]
  disabled: boolean
  command: (action: Command) => Promise<boolean>
}>()

async function changeRecipe(event: Event) {
  const select = event.currentTarget as HTMLSelectElement
  if (!await props.command({ action: 'select-recipe', id: select.value })) select.value = props.selected
}
</script>

<template>
  <div class="recipe-select-group">
    <label class="recipe-picker">
      <span>Selected recipe</span>
      <select :value="selected" :disabled="disabled" @change="changeRecipe">
        <option v-for="recipe in recipes" :key="recipe.id" :value="recipe.id">
          {{ recipe.name }}{{ recipe.kind === 'dry-run' ? ' (Dry run)' : '' }}
        </option>
      </select>
    </label>
    <p class="recipe-meta"><slot /> · <a href="/recipes" data-nav="recipes">Edit recipes</a></p>
  </div>
</template>
