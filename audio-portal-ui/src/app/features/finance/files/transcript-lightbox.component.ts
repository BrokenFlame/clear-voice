import { Component, inject, signal, Input, OnInit } from '@angular/core';
import { DatePipe } from '@angular/common';
import { MatIconModule } from '@angular/material/icon';
import { MatButtonModule } from '@angular/material/button';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import {
  ApiService,
  TranscriptionResultResponse,
  TranscriptSegment,
  TranscriptionStatus,
} from '../../../core/services/api.service';

@Component({
  selector: 'cv-transcript-lightbox',
  standalone: true,
  imports: [DatePipe, MatIconModule, MatButtonModule, MatSnackBarModule],
  template: `
    <!-- Backdrop -->
    <div class="lb-backdrop" (click)="close.emit()" role="presentation"></div>

    <!-- Panel -->
    <div class="lb-panel" role="dialog" aria-modal="true"
         [attr.aria-label]="'Transcript: ' + filename">

      <!-- Header -->
      <div class="lb-header">
        <div class="lb-header-info">
          <mat-icon class="lb-header-icon">subtitles</mat-icon>
          <div>
            <div class="lb-title">Transcript</div>
            <div class="lb-subtitle">{{ filename }}</div>
          </div>
        </div>
        <button class="lb-close" (click)="close.emit()" aria-label="Close transcript">
          <mat-icon>close</mat-icon>
        </button>
      </div>

      <!-- Status / meta bar -->
      <div class="lb-meta">
        @if (result(); as r) {
          <span class="lb-status-badge" [class]="statusClass(r.status)">
            <mat-icon style="font-size:13px;width:13px;height:13px;">{{ statusIcon(r.status) }}</mat-icon>
            {{ statusLabel(r.status) }}
          </span>
          @if (r.status === 'Completed') {
            @if (r.modelUsed) {
              <span class="lb-chip">Whisper {{ r.modelUsed }}</span>
            }
            @if (r.deviceUsed) {
              <span class="lb-chip">{{ r.deviceUsed }}</span>
            }
            @if (r.durationSeconds) {
              <span class="lb-chip">{{ r.durationSeconds | number:'1.1-1' }}s</span>
            }
            @if (speakerCount(); as n) {
              <span class="lb-chip">{{ n }} speaker{{ n === 1 ? '' : 's' }}</span>
            }
          }
          @if (r.status === 'Failed') {
            <button mat-stroked-button color="warn" style="font-size:12px;margin-left:auto;"
              (click)="retry()">
              <mat-icon>refresh</mat-icon> Retry
            </button>
          }
        }
        @if (loading()) {
          <span style="font-size:13px;color:#9aa3b0;">Loading…</span>
        }
      </div>

      <!-- Body -->
      <div class="lb-body">

        @if (loading()) {
          <div class="lb-empty">
            <div class="lb-spinner"></div>
            <div>Loading transcript…</div>
          </div>
        }

        @else if (result(); as r) {

          @if (r.status === 'NotStarted') {
            <div class="lb-empty">
              <mat-icon style="font-size:32px;color:#9aa3b0;">hourglass_empty</mat-icon>
              <div>Transcription has not been queued yet.</div>
            </div>
          }

          @else if (r.status === 'Pending' || r.status === 'Processing') {
            <div class="lb-empty">
              <div class="lb-spinner"></div>
              <div>
                Transcription is {{ r.status === 'Pending' ? 'queued' : 'in progress' }}…
              </div>
              <div style="font-size:12px;color:#9aa3b0;margin-top:4px;">
                This may take a few minutes for longer recordings.
              </div>
            </div>
          }

          @else if (r.status === 'Failed') {
            <div class="lb-empty">
              <mat-icon style="font-size:32px;color:#e24b4a;">error_outline</mat-icon>
              <div>Transcription failed.</div>
              @if (r.errorMessage) {
                <div class="lb-error-detail">{{ r.errorMessage }}</div>
              }
            </div>
          }

          @else if (r.status === 'Completed' && r.segments && r.segments.length > 0) {
            <!-- Tab bar -->
            <div class="lb-tabs">
              <button class="lb-tab" [class.active]="view() === 'segments'" (click)="view.set('segments')">
                By speaker
              </button>
              <button class="lb-tab" [class.active]="view() === 'text'" (click)="view.set('text')">
                Full text
              </button>
            </div>

            @if (view() === 'segments') {
              <!-- Speaker-labelled segments -->
              <div class="lb-segments">
                @for (seg of r.segments!; track $index) {
                  <div class="lb-seg" [class]="'lb-seg--' + speakerIndex(seg.speaker)">
                    <div class="lb-seg-header">
                      <span class="lb-speaker" [class]="'lb-speaker--' + speakerIndex(seg.speaker)">
                        {{ seg.speaker }}
                      </span>
                      <span class="lb-timestamp">{{ fmtTime(seg.startSeconds) }}</span>
                    </div>
                    <div class="lb-seg-text">{{ seg.text }}</div>
                  </div>
                }
              </div>
            }

            @if (view() === 'text') {
              <!-- Plain text copy-paste view -->
              <div class="lb-fulltext">
                <button class="lb-copy" (click)="copyText(r.fullText!)">
                  <mat-icon style="font-size:15px;">content_copy</mat-icon>
                  Copy
                </button>
                <pre class="lb-pre">{{ r.fullText }}</pre>
              </div>
            }
          }

          @else if (r.status === 'Completed') {
            <div class="lb-empty">
              <mat-icon style="font-size:32px;color:#9aa3b0;">text_snippet</mat-icon>
              <div>Transcript is empty.</div>
            </div>
          }
        }
      </div>
    </div>
  `,
  styles: [`
    .lb-backdrop {
      position: fixed; inset: 0; z-index: 200;
      background: rgba(12,22,40,0.65);
      backdrop-filter: blur(2px);
    }
    .lb-panel {
      position: fixed; z-index: 201;
      top: 5vh; bottom: 5vh;
      right: 0; width: min(680px, 100vw);
      background: #fff;
      border-radius: 12px 0 0 12px;
      display: flex; flex-direction: column;
      box-shadow: -4px 0 40px rgba(0,0,0,0.18);
      overflow: hidden;
    }

    /* Header */
    .lb-header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 16px 20px; border-bottom: 0.5px solid #e2e5ea;
      background: #0c1628; flex-shrink: 0;
    }
    .lb-header-info { display: flex; align-items: center; gap: 12px; }
    .lb-header-icon { color: #5b9cf6; font-size: 22px; }
    .lb-title { font-size: 15px; font-weight: 500; color: #e8edf5; }
    .lb-subtitle {
      font-size: 12px; color: rgba(255,255,255,0.45);
      max-width: 460px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .lb-close {
      background: rgba(255,255,255,0.08); border: 0.5px solid rgba(255,255,255,0.15);
      border-radius: 6px; cursor: pointer; color: rgba(255,255,255,0.6);
      display: flex; align-items: center; padding: 5px;
      &:hover { background: rgba(255,255,255,0.15); color: #fff; }
    }

    /* Meta bar */
    .lb-meta {
      display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
      padding: 10px 20px; border-bottom: 0.5px solid #e2e5ea;
      background: #fafbfc; flex-shrink: 0;
    }
    .lb-status-badge {
      display: inline-flex; align-items: center; gap: 4px;
      border-radius: 5px; padding: 3px 8px; font-size: 11px; font-weight: 500;
      &.status-completed { background: #eaf3de; color: #27500a; }
      &.status-pending   { background: #faeeda; color: #633806; }
      &.status-processing{ background: #eef3fb; color: #0c447c; }
      &.status-failed    { background: #fcebeb; color: #791f1f; }
      &.status-notstarted{ background: #f4f5f7; color: #4a5568; }
    }
    .lb-chip {
      background: #f4f5f7; border-radius: 4px;
      padding: 2px 8px; font-size: 11px; color: #4a5568;
    }

    /* Body */
    .lb-body { flex: 1; overflow-y: auto; display: flex; flex-direction: column; }
    .lb-empty {
      flex: 1; display: flex; flex-direction: column;
      align-items: center; justify-content: center;
      gap: 8px; color: #6b7a90; font-size: 14px; padding: 40px;
      text-align: center;
    }
    .lb-error-detail {
      font-size: 12px; color: #9aa3b0; margin-top: 4px;
      font-family: monospace; max-width: 400px; word-break: break-all;
    }

    /* Spinner */
    .lb-spinner {
      width: 28px; height: 28px; border: 2px solid #e2e5ea;
      border-top-color: #2563a8; border-radius: 50%;
      animation: spin 0.8s linear infinite;
    }
    @keyframes spin { to { transform: rotate(360deg); } }

    /* Tabs */
    .lb-tabs {
      display: flex; border-bottom: 0.5px solid #e2e5ea;
      padding: 0 20px; flex-shrink: 0; background: #fff;
    }
    .lb-tab {
      padding: 10px 16px; font-size: 13px; color: #6b7a90;
      background: none; border: none; border-bottom: 2px solid transparent;
      cursor: pointer; font-family: 'DM Sans', sans-serif;
      &:hover { color: #1a2740; }
      &.active { color: #2563a8; border-bottom-color: #2563a8; font-weight: 500; }
    }

    /* Speaker segments */
    .lb-segments { padding: 16px 20px; display: flex; flex-direction: column; gap: 12px; }
    .lb-seg {
      border-radius: 8px; padding: 10px 14px;
      background: #f8fafe; border-left: 3px solid #b5d4f4;
      &.lb-seg--1 { background: #f0faf0; border-left-color: #7dc98a; }
      &.lb-seg--2 { background: #fdf6ee; border-left-color: #f0a050; }
      &.lb-seg--3 { background: #f5eeff; border-left-color: #9b6fd4; }
      &.lb-seg--4 { background: #fff0f0; border-left-color: #e06060; }
    }
    .lb-seg-header {
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 5px;
    }
    .lb-speaker {
      font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
      text-transform: uppercase; color: #2563a8;
      &.lb-speaker--1 { color: #2a7a35; }
      &.lb-speaker--2 { color: #b06010; }
      &.lb-speaker--3 { color: #6a40a0; }
      &.lb-speaker--4 { color: #a02020; }
    }
    .lb-timestamp { font-size: 11px; color: #9aa3b0; font-family: monospace; }
    .lb-seg-text { font-size: 14px; color: #1a2740; line-height: 1.5; }

    /* Full text view */
    .lb-fulltext { padding: 16px 20px; position: relative; }
    .lb-copy {
      position: absolute; top: 20px; right: 24px;
      display: flex; align-items: center; gap: 4px;
      font-size: 12px; color: #6b7a90; background: #f4f5f7;
      border: 0.5px solid #e2e5ea; border-radius: 6px;
      padding: 4px 10px; cursor: pointer; font-family: 'DM Sans', sans-serif;
      &:hover { background: #eef3fb; color: #2563a8; }
    }
    .lb-pre {
      font-family: 'DM Sans', monospace; font-size: 13px; color: #1a2740;
      line-height: 1.7; white-space: pre-wrap; word-break: break-word;
      padding-top: 8px;
    }
  `],
})
export class TranscriptLightboxComponent implements OnInit {
  private api = inject(ApiService);
  private snack = inject(MatSnackBar);

  @Input() fileId!: string;
  @Input() filename!: string;

  // Must use EventEmitter declared via @Output, but for simplicity with
  // signal-based approach we expose it as a property for the parent to handle.
  close = { emit: () => {} };  // set by parent

  result = signal<TranscriptionResultResponse | null>(null);
  loading = signal(true);
  view = signal<'segments' | 'text'>('segments');

  private _speakerIndexMap = new Map<string, number>();

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.loading.set(true);
    this.api.getTranscript(this.fileId).subscribe({
      next: r => { this.result.set(r); this.loading.set(false); },
      error: () => { this.loading.set(false); },
    });
  }

  retry(): void {
    this.api.retryTranscription(this.fileId).subscribe({
      next: () => {
        this.snack.open('Transcription re-queued', 'Dismiss', { duration: 3000 });
        this.load();
      },
      error: () => this.snack.open('Retry failed', 'Dismiss', { duration: 3000 }),
    });
  }

  speakerCount(): number {
    const segs = this.result()?.segments;
    if (!segs) return 0;
    return new Set(segs.map(s => s.speaker)).size;
  }

  speakerIndex(speaker: string): number {
    if (!this._speakerIndexMap.has(speaker)) {
      this._speakerIndexMap.set(speaker, this._speakerIndexMap.size + 1);
    }
    return Math.min(this._speakerIndexMap.get(speaker)!, 4);
  }

  statusClass(status: string): string {
    return `status-${status.toLowerCase()}`;
  }

  statusIcon(status: string): string {
    const icons: Record<string, string> = {
      Completed: 'check_circle', Pending: 'schedule',
      Processing: 'sync', Failed: 'error', NotStarted: 'radio_button_unchecked',
    };
    return icons[status] ?? 'info';
  }

  statusLabel(status: string): string {
    const labels: Record<string, string> = {
      Completed: 'Transcribed', Pending: 'Queued',
      Processing: 'Transcribing…', Failed: 'Failed', NotStarted: 'Not started',
    };
    return labels[status] ?? status;
  }

  fmtTime(s: number): string {
    const m = Math.floor(s / 60);
    const sec = Math.floor(s % 60).toString().padStart(2, '0');
    return `${m}:${sec}`;
  }

  copyText(text: string): void {
    navigator.clipboard.writeText(text).then(() => {
      this.snack.open('Copied to clipboard', 'Dismiss', { duration: 2000 });
    });
  }
}
