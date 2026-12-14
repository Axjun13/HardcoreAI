<script lang="ts">
  // The HardcoreAI logo. "mark" is the H symbol (purple in both themes);
  // "horizontal" and "vertical" include the name, so they switch to the
  // white version in the dark theme (body without .light-theme).
  import markColor from "../../assets/brand/mark-color.png";
  import horizontalColor from "../../assets/brand/horizontal-color.png";
  import horizontalWhite from "../../assets/brand/horizontal-white.png";
  import verticalColor from "../../assets/brand/vertical-color.png";
  import verticalWhite from "../../assets/brand/vertical-white.png";

  export let variant: "mark" | "horizontal" | "vertical" = "mark";
  /** Height in CSS pixels. */
  export let size = 24;
  export let label = "HardcoreAI";

  const sources = {
    mark: { light: markColor, dark: markColor },
    horizontal: { light: horizontalColor, dark: horizontalWhite },
    vertical: { light: verticalColor, dark: verticalWhite },
  };
  $: src = sources[variant];
</script>

{#if src.light === src.dark}
  <img class="hc-brand" src={src.light} alt={label} style:height="{size}px" draggable="false" />
{:else}
  <span class="hc-brand" role="img" aria-label={label}>
    <img class="hc-brand-on-dark" src={src.dark} alt="" style:height="{size}px" draggable="false" />
    <img class="hc-brand-on-light" src={src.light} alt="" style:height="{size}px" draggable="false" />
  </span>
{/if}
