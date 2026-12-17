// 工具箱 page: small helpers that do not need a project — download a video (or its
// audio) from a link with yt-dlp, and convert NetEase .ncm files.
// A page in both modes (详细模式 sidebar, 极简模式 nav) rather than a modal, so the run log stays visible.

import { Link2, Video } from 'lucide-react';
import { useState } from 'react';
import { downloadVideo } from '@/lib/api';
import { fmtBytes } from '@/lib/format';
import { run, toast } from '@/store/app';
import { Button, Field, Input, Select } from '@/components/ui';
import { DirInput } from '@/components/DirInput';
import { NcmConvertCard } from '@/pages/input/NcmConvertCard';

const DIR_KEY = 'milikara.toolsDownloadDir';

export function ToolsPanel() {
  const [dir, setDir] = useState(() => localStorage.getItem(DIR_KEY) ?? '');
  const saveDir = dir.trim();

  const changeDir = (v: string) => {
    setDir(v);
    localStorage.setItem(DIR_KEY, v.trim());
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">工具箱</h1>
        <p className="mt-1.5 max-w-3xl text-sm leading-6 text-muted">
          不需要项目的小工具：下载视频 / 音频，转换网易云 NCM 文件。
        </p>
      </div>
      <div className="space-y-5">
        <Field label="保存位置" hint="视频下载和 NCM 转换都保存到这里；留空则保存到默认的 Source 文件夹">
          <DirInput value={dir} onChange={changeDir}
            placeholder="默认：Source 文件夹" ariaLabel="保存位置" />
        </Field>
        <section className="space-y-2">
          <h4 className="text-[13px] font-semibold">视频下载</h4>
          <VideoDownloadCard dir={saveDir} />
        </section>
        <section className="space-y-2">
          <h4 className="text-[13px] font-semibold">NCM 下载转换</h4>
          <NcmConvertCard saveDir={saveDir} />
        </section>
      </div>
    </div>
  );
}

function VideoDownloadCard({ dir }: { dir: string }) {
  const [url, setUrl] = useState('');
  const [kind, setKind] = useState<'video' | 'audio'>('video');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<{ filename: string; path: string; size: number } | null>(null);

  const start = () => run(async () => {
    const link = url.trim();
    if (!link) {
      toast('error', '请粘贴视频链接');
      return;
    }
    setBusy(true);
    setSaved(null);
    try {
      const r = await downloadVideo(link, kind, dir);
      setSaved(r);
      toast('ok', '下载完成', `${r.filename} · ${fmtBytes(r.size)}`);
    } finally {
      setBusy(false);
    }
  }, '视频下载失败');

  return (
    <div className="rounded-xl border border-line bg-surface-2/40 p-4">
      <div className="flex items-start gap-3">
        <div className="grid size-10 shrink-0 place-items-center rounded-xl bg-accent-soft text-accent">
          <Video className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[13px] font-semibold">视频 / 音频下载</div>
          <div className="mt-0.5 text-xs text-muted">
            粘贴视频页面链接，用 yt-dlp 下载为 MP4（或只取声音转 MP3），保存到上面设置的文件夹。下载需要能连上对应的网站。
          </div>
        </div>
      </div>

      <div className="mt-3 grid gap-3 sm:grid-cols-[1fr_10rem]">
        <Field label="链接">
          <Input value={url} onChange={(e) => setUrl(e.target.value)} disabled={busy}
            placeholder="https://www.youtube.com/watch?v=…" aria-label="视频链接" />
        </Field>
        <Field label="下载内容">
          <Select value={kind} onChange={(e) => setKind(e.target.value as 'video' | 'audio')} disabled={busy} aria-label="下载内容">
            <option value="video">视频（MP4）</option>
            <option value="audio">仅音频（MP3）</option>
          </Select>
        </Field>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <div className="flex min-w-0 flex-1 items-center gap-1.5 text-xs text-muted">
          <Link2 className="size-3.5 shrink-0" />
          <span className="truncate">支持 YouTube、Bilibili 等 yt-dlp 支持的站点</span>
        </div>
        <Button onClick={start} disabled={busy || !url.trim()} aria-label="开始下载">
          {busy ? '下载中…' : '开始下载'}
        </Button>
      </div>

      {saved && (
        <div className="mt-3 rounded-lg border border-line bg-surface px-3 py-2.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <span className="min-w-0 truncate font-medium" title={saved.filename}>{saved.filename}</span>
            <span className="tabular text-muted">{fmtBytes(saved.size)}</span>
          </div>
          <div className="mt-1 text-xs break-all text-muted" title={saved.path}>已保存到 {saved.path}</div>
        </div>
      )}
    </div>
  );
}
