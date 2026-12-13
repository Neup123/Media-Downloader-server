import type { ReactNode } from 'react';
import { translate, type Locale } from './i18n';
import { isTerminalStatus } from './job-statuses.generated';

export type JobCardData = {
  id: string;
  url: string;
  engine: string;
  output_engine?: string | null;
  status: string;
  can_stop?: boolean;
  stop_requested?: boolean;
  progress?: Record<string, unknown>;
  output_files?: { filename: string; size_bytes: number; verified: boolean; skipped?: boolean; skip_reason?: string; path?: string }[];
  log_text?: string;
  error?: string | null;
  created_at?: string;
};
type Operation = 'cancel' | 'retry' | 'redeliver' | 'stop';
type Props = { job: JobCardData; expanded: boolean; onToggle: () => void; onAction: (action: Operation) => void; locale?: Locale };

function amount(input: unknown): string {
  const n = Number(input);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1024) return Math.round(n) + ' B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = n, unit = -1;
  do { value /= 1024; unit++; } while (value >= 1024 && unit < units.length - 1);
  return value.toFixed(value < 10 ? 1 : 0) + ' ' + units[unit];
}
export function jobTitle(job: JobCardData): string {
  if (job.output_files?.[0]?.filename) return job.output_files[0].filename;
  try {
    const url = new URL(job.url);
    const last = decodeURIComponent(url.pathname.split('/').filter(Boolean).pop() || '');
    return last || url.hostname || 'Download';
  } catch {
    return 'Download';
  }
}
export function filesLocation(job: JobCardData): string | null {
  const file = job.output_files?.find(item => item.verified && typeof item.path === 'string');
  if (!file?.path) return null;
  try {
    const u = new URL(file.path);
    if (u.protocol !== 'https:' || u.username || u.password) return null;
    const marker = '/remote.php/dav/files/';
    const index = u.pathname.indexOf(marker);
    if (index < 0) return null;
    const relative = u.pathname.slice(index + marker.length).split('/');
    if (relative.length < 2) return null;
    const dir = '/' + relative.slice(1, -1).map(decodeURIComponent).join('/');
    return u.origin + u.pathname.slice(0, index) + '/apps/files/files?dir=' + encodeURIComponent(dir);
  } catch { return null; }
}
function symbol(job: JobCardData): string {
  if (job.engine === 'gallery-dl' || job.engine === 'get-sauce') return '▧';
  if (/\.(mp3|ogg|wav|flac)(?:$|\?)/i.test(job.url)) return '♫';
  if (/\.(mp4|mkv|webm)(?:$|\?)/i.test(job.url) || job.engine === 'yt-dlp') return '▶';
  return '↓';
}
export function JobCard({job, expanded, onToggle, onAction, locale = 'en'}: Props) {
  const t = (english: string) => translate(locale, english);
  const percentage = Number(job.progress?.percent);
  const percent = Number.isFinite(percentage) ? Math.max(0, Math.min(100, percentage)) : null;
  const verified = Boolean(job.output_files?.length) && job.output_files!.every(file => file.verified);
  const fileLink = job.status === 'completed' && verified ? filesLocation(job) : null;
  const actionButton = (label: string, action: Operation, style = 'secondary'): ReactNode =>
    <button type="button" className={'small ' + style} onClick={() => onAction(action)}>{t(label)}</button>;
  const progressText = job.status === 'completed'
    ? verified ? t('Delivered ✓ Verified') : t('Completed — checking delivery')
    : job.status === 'skipped' ? t('Skipped')
    : job.status === 'failed' ? t('Failed — ') + (job.error || t('Check the log and try again'))
    : job.status === 'cancelled' ? t('Cancelled')
    : job.status === 'downloading' && job.engine === 'streamlink' && job.stop_requested
      ? t('Finalizing recording…')
    : job.status === 'downloading'
      ? t('Downloading') + (percent === null ? '' : ' ' + percent.toFixed(0) + '%') +
        (Number(job.progress?.speed_bytes_per_second) > 0
          ? ' · ' + amount(job.progress?.speed_bytes_per_second) + '/s' : '')
      : job.status === 'delivering' ? t('Delivering to your destination')
      : job.status === 'queued' ? t('Queued') : job.status.replace(/-/g, ' ');
  return <article className={'job-card job-' + job.status}>
    <div className="job-card-head">
      <span className="job-card-icon" aria-hidden="true">{symbol(job)}</span>
      <div className="job-card-info">
        <button type="button" className="job-card-title" onClick={onToggle}
          aria-expanded={expanded} aria-label={t('Details for ') + jobTitle(job)}>{t(jobTitle(job))}</button>
        <div className="job-card-state" role="status" aria-live="polite" aria-atomic="true" title={job.status === "skipped" ? t("A file already exists at the destination. The existing file was kept.") : undefined}>{progressText}</div>
        <div className="job-card-meta"><bdi>{job.engine}</bdi>
          {job.output_engine && job.output_engine !== job.engine &&
            <span> · {t("Downloaded with")} <bdi>{job.output_engine}</bdi></span>}
          {!isTerminalStatus(job.status) && job.progress?.downloaded_bytes !== undefined &&
            <span> · {amount(job.progress.downloaded_bytes)} {t('downloaded')}</span>}
        </div>
      </div>
    </div>
    {!isTerminalStatus(job.status) && <div className="progress-track" role="progressbar"
      aria-label={t('Download progress for ') + jobTitle(job)}
      aria-valuenow={percent ?? undefined} aria-valuemin={0} aria-valuemax={100}>
      <div className="progress-fill" style={{width: (percent ?? 0) + '%'}} /></div>}
    <div className="job-actions">
      {job.engine === 'streamlink' && job.status === 'downloading' && job.can_stop === true && !job.stop_requested && actionButton('Stop recording', 'stop')}
      {!isTerminalStatus(job.status) && actionButton('Cancel', 'cancel', 'danger')}
      {(job.status === 'failed' || job.status === 'cancelled') && actionButton('Try again', 'retry')}
      {(job.status === 'completed' || job.status === 'skipped') && actionButton('Re-deliver', 'redeliver')}
      {fileLink && <a className="small secondary job-card-file-link" href={fileLink}
        target="_blank" rel="noopener noreferrer">{t('Open in Files')}</a>}
      <button type="button" className="small secondary" onClick={onToggle}
        aria-expanded={expanded}>{t(expanded ? 'Hide details' : 'Details')}</button>
    </div>
    {expanded && <div className="job-card-details">
      {!!job.output_files?.length && <div className="outputs">
        <strong>{t('Delivered files')}</strong>
        {job.output_files.map((file, index) => <div className="output-row" key={index}>
          <span>{file.filename}</span><span>{amount(file.size_bytes)}</span>
          <span>{t(file.verified ? '✓ Verified' : 'Not verified')}</span>
        </div>)}
      </div>}
      {job.error && <p className="error-box">{job.error}</p>}
      <details><summary>{t('Technical log (advanced)')}</summary>
        <pre className="log">{job.log_text || t('No log output yet.')}</pre>
      </details>
    </div>}
  </article>;
}
