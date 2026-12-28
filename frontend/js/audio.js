/**
 * Web Audio API synthesized sound feedback for barcode scanning & library actions.
 * Zero external audio files — 100% offline & instant.
 */

const STORAGE_KEY = 'hlib_sound_enabled';

class SoundEngine {
  constructor() {
    this._ctx = null;
    this._enabled = this._loadPref();
  }

  _loadPref() {
    try {
      const val = localStorage.getItem(STORAGE_KEY);
      return val === null ? true : val === '1';
    } catch {
      return true;
    }
  }

  get enabled() {
    return this._enabled;
  }

  setEnabled(flag) {
    this._enabled = Boolean(flag);
    try {
      localStorage.setItem(STORAGE_KEY, this._enabled ? '1' : '0');
    } catch {
      // ignore storage errors
    }
  }

  toggle() {
    this.setEnabled(!this._enabled);
    if (this._enabled) {
      this.playClick();
    }
    return this._enabled;
  }

  _ensureContext() {
    if (!this._enabled) return null;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    if (!this._ctx) {
      this._ctx = new AudioCtx();
    }
    if (this._ctx.state === 'suspended') {
      this._ctx.resume().catch(() => {});
    }
    return this._ctx;
  }

  _tone(ctx, freq, startOffset, duration, type = 'sine', peakGain = 0.14) {
    const now = ctx.currentTime + startOffset;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, now);

    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(peakGain, now + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + duration);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + duration + 0.02);
  }

  /** Pleasant rising major chime — new book added */
  playSuccess() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 587.33, 0, 0.14, 'sine', 0.13);      // D5
    this._tone(ctx, 880.0, 0.09, 0.24, 'triangle', 0.12); // A5
  }

  /** Distinct double tone — duplicate ISBN detected */
  playDuplicate() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 523.25, 0, 0.11, 'triangle', 0.14);    // C5
    this._tone(ctx, 523.25, 0.14, 0.13, 'triangle', 0.14); // C5
  }

  /** Soft warm pulse — offline queued / pending metadata */
  playQueued() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 440.0, 0, 0.12, 'sine', 0.11);    // A4
    this._tone(ctx, 554.37, 0.11, 0.18, 'sine', 0.10); // C#5
  }

  /** Low buzz — invalid ISBN or scan failure */
  playError() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 196.0, 0, 0.16, 'sawtooth', 0.09);  // G3
    this._tone(ctx, 155.56, 0.13, 0.22, 'sawtooth', 0.09); // Eb3
  }

  /** Subtle notification pop — remote mobile scan received via SSE */
  playRemotePush() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 659.25, 0, 0.09, 'sine', 0.10); // E5
    this._tone(ctx, 783.99, 0.07, 0.14, 'sine', 0.11); // G5
    this._tone(ctx, 1046.5, 0.14, 0.18, 'sine', 0.09); // C6
  }

  /** Tiny UI tick */
  playClick() {
    const ctx = this._ensureContext();
    if (!ctx) return;
    this._tone(ctx, 720, 0, 0.05, 'sine', 0.06);
  }
}

export const soundEngine = new SoundEngine();
