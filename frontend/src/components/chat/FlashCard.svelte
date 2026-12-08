<script lang="ts">
  // Gate 3: the only irreversible step. Shows what the existing flash
  // endpoint will do and never runs it without an explicit click.
  import type { BuildOutcome, FlashOutcome } from "../../store";

  export let boardLabel: string | null = null;
  export let mcu: string | null = null;
  export let probe: string | null = null;
  export let deviceConnected = false;
  export let deviceDetail = "";
  export let build: BuildOutcome | null = null;
  export let flashSize: string | null = null;
  export let flashing = false;
  export let result: FlashOutcome | null = null;
  export let skipConfirm = false;
  export let onFlash: (rememberForSession: boolean) => void;
  export let onReview: () => void;
  export let onMonitor: () => void;

  let remember = false;
  $: canFlash = !!boardLabel && !flashing && (build ? build.success : true);
</script>

{#if result && !flashing}
  <div class="hc-card hc-flash">
    <div class="hc-card-pad">
      {#if result.flashed}
        <h3 class="hc-card-title"><span class="hc-ok">Flashed.</span> The target was reset.</h3>
        <p class="hc-card-text">The upload finished and the probe reported success. Open the serial monitor to watch it run.</p>
      {:else if result.reason === "no_device"}
        <h3 class="hc-card-title"><span class="hc-warn">Nothing was flashed.</span></h3>
        <p class="hc-card-text">No debugger or board was detected. Connect the probe and try again.</p>
      {:else}
        <h3 class="hc-card-title"><span class="hc-err">Flash failed</span>{result.reason ? ` — ${result.reason}` : ""}{result.returncode != null ? ` (exit ${result.returncode})` : ""}</h3>
        <p class="hc-card-text">The upload tool reported an error. The full output is in the Build tab.</p>
      {/if}
    </div>
    <div class="hc-flash-foot">
      {#if result.flashed}
        <button type="button" class="hc-btn primary" onclick={onMonitor}>Open serial monitor</button>
      {/if}
      <button type="button" class="hc-btn" disabled={!canFlash} onclick={() => onFlash(false)}>Flash again</button>
      <button type="button" class="hc-btn ghost" onclick={onReview}>Review the code</button>
    </div>
  </div>
{:else}
  <div class="hc-card hc-flash">
    <div class="hc-card-pad">
      <h3 class="hc-card-title">{flashing ? "Flashing…" : "Flash this to the board?"}</h3>
      <p class="hc-card-text">
        This runs the project's upload step and replaces the firmware currently on the connected target{flashSize ? ` with ${flashSize}` : ""}.
        {#if !deviceConnected}<span class="hc-warn"> No debugger is detected right now — the backend will refuse to flash until one is connected.</span>{/if}
      </p>
      <dl>
        <dt>target</dt><dd>{boardLabel ? `${boardLabel}${mcu && mcu !== boardLabel ? ` · ${mcu}` : ""}` : "no board selected"}</dd>
        <dt>probe</dt><dd>{deviceConnected ? `${probe || "debugger"}${deviceDetail ? ` · ${deviceDetail}` : ""}` : "not detected"}</dd>
        <dt>image</dt><dd>{build?.firmwarePath || "built from the current sources by the upload step"}</dd>
        <dt>verify</dt><dd>reported by the upload tool</dd>
        <dt>rollback</dt><dd>not available — the previous image is not backed up</dd>
      </dl>
    </div>
    <div class="hc-flash-foot">
      <button type="button" class="hc-btn primary" disabled={!canFlash} onclick={() => onFlash(remember)}>{flashing ? "Flashing…" : "Flash now"}</button>
      <button type="button" class="hc-btn" onclick={onReview}>Review the code first</button>
      {#if !skipConfirm}
        <label class="hc-check"><input type="checkbox" bind:checked={remember} /> Don't ask again this session</label>
      {/if}
    </div>
  </div>
{/if}
