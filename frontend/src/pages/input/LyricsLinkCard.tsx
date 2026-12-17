// 共享歌词: use another project's lyrics (text, 读音与发音单元, 翻译, 设置) and keep them in sync.

import { Link2, RefreshCw, Share2, Unlink } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api';
import { fmtRelative } from '@/lib/format';
import type { LyricsLink, ProjectListItem, ProjectView } from '@/lib/types';
import { loadProjects, ppath, run, setPV, toast, useApp, useProject, useView } from '@/store/app';
import { Badge, Button, Card, CardBody, CardHeader, ConfirmButton, Field, Select, Switch } from '@/components/ui';
import { HelpButton } from '@/components/guide/Help';

export function LyricsLinkCard() {
  const project = useProject()!;
  const view = useView();
  const projects = useApp((s) => s.projects);
  const link: LyricsLink | null = view?.lyrics_link ?? null;
  const [sourceId, setSourceId] = useState('');
  const [busy, setBusy] = useState(false);
  const tried = useRef('');

  useEffect(() => { void loadProjects().catch(() => undefined); }, []);

  const others = projects.filter((p) => p.id !== project.id);

  const apply = (pv: ProjectView, report: any, quiet = false) => {
    setPV(pv);
    const parts = [];
    if (report?.added) parts.push(`新增 ${report.added} 行`);
    if (report?.updated) parts.push(`更新 ${report.updated} 行`);
    if (report?.kept_local) parts.push(`保留本地 ${report.kept_local} 行`);
    const body = parts.join('，') || undefined;
    if (quiet) toast('ok', `已从《${pv.view.lyrics_link?.name ?? '其他项目'}》同步歌词`, body);
    else toast('ok', '已导入歌词', body ?? '歌词、翻译与读音都来自该项目');
    for (const m of report?.messages ?? []) toast('warn', m);
  };

  const doImport = () => run(async () => {
    setBusy(true);
    try {
      const pv = await api.post<ProjectView>(ppath('/lyrics/from-project'), { source_id: sourceId });
      apply(pv, pv.report);
      setSourceId('');
    } finally {
      setBusy(false);
    }
  }, '导入歌词失败');

  const doSync = (quiet = false) => run(async () => {
    setBusy(true);
    try {
      const pv = await api.post<ProjectView>(ppath('/lyrics/sync'));
      if (pv.report?.missing) toast('warn', '来源项目已被删除', '这份歌词留在当前项目里，不再同步');
      else if (pv.report?.changed) apply(pv, pv.report, quiet);
      else if (!quiet) toast('ok', '歌词已是最新');
      else setPV(pv);
      return pv;
    } finally {
      setBusy(false);
    }
  }, '同步歌词失败');

  // 自动同步: the source project's lyrics changed since the last sync
  useEffect(() => {
    if (!link || !link.auto || link.missing || !link.stale || busy) return;
    const key = `${link.project_id}:${link.synced_at}:${link.stale}`;
    if (tried.current === key) return;
    tried.current = key;
    void doSync(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [link?.project_id, link?.synced_at, link?.stale, link?.auto, link?.missing]);

  const setAuto = (auto: boolean) => run(async () => {
    setPV(await api.patch<ProjectView>(ppath('/lyrics/link'), { auto }));
  }, '设置失败');

  const setWithTimes = (withTimes: boolean) => run(async () => {
    const pv = await api.patch<ProjectView>(ppath('/lyrics/link'), { with_times: withTimes });
    setPV(pv);
    if (withTimes) await doSync(true);
    else toast('ok', '行时间与锚点留在本项目', '之后的同步只更新文字、读音与设置');
  }, '设置失败');

  const unlink = () => run(async () => {
    setPV(await api.del<ProjectView>(ppath('/lyrics/link')));
    toast('ok', '已解除关联', '歌词留在当前项目里，成为它自己的歌词');
  }, '解除关联失败');

  return (
    <Card>
      <CardHeader
        title="共享歌词"
        icon={<Share2 className="size-4" />}
        help={<HelpButton k="input.lyricsLink" />}
        description="同一首歌的另一个版本（同一份时间轴）可以从这个项目导入歌词并保持同步：正文、类型、对齐开关、声部、演唱者、翻译、音译，以及读音与发音单元、行时间与锚点、歌词语言和整体偏移。"
        actions={link && !link.missing ? <Badge tone={link.stale ? 'warn' : 'accent'} dot>{link.stale ? '待同步' : '已同步'}</Badge> : undefined}
      />
      <CardBody>
        {link ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-line bg-surface-2/40 px-3 py-2.5">
              <Link2 className="size-4 shrink-0 text-muted" />
              <span className="whitespace-nowrap text-[13px] font-medium">{link.name || link.project_id}</span>
              {link.missing
                ? <Badge tone="warn">来源项目已删除</Badge>
                : <Badge tone="neutral">{link.lines} 行 · 读音 {link.readings} · 翻译 {link.translations}{link.timed ? ` · 时间 ${link.timed}` : ''}</Badge>}
              <span className="ml-auto whitespace-nowrap text-xs text-subtle">上次同步 {fmtRelative(link.synced_at)}</span>
            </div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <Button size="sm" variant={link.stale && !link.missing ? 'primary' : 'secondary'} loading={busy}
                disabled={link.missing} onClick={() => doSync()} icon={<RefreshCw className="size-3.5" />}>
                立即同步
              </Button>
              <Switch checked={link.auto} onChange={setAuto} label="源项目改动时自动同步" disabled={link.missing} />
              <Switch checked={link.with_times} onChange={setWithTimes} label="同步行时间与锚点" disabled={link.missing} />
              <ConfirmButton size="sm" variant="ghost" className="ml-auto text-muted" question="解除关联？" confirmLabel="解除"
                onConfirm={() => void unlink()} icon={<Unlink className="size-3.5" />}>
                解除关联
              </ConfirmButton>
            </div>
            <p className="text-xs text-subtle">
              同步按行匹配：来源里新增、删除、修改的行会同步过来，本项目自己加的行保留在末尾。
              {link.with_times
                ? '行时间、锚点与整体偏移也来自来源项目（来源没有时间的项目不会清空本项目的时间）；已对齐的结果会按歌词内容的变化标记过期。'
                : '行时间与锚点属于本项目，只同步文字、读音与设置。'}
            </p>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-end gap-3">
              <Field label="从其他项目导入歌词" className="min-w-56 flex-1"
                hint={others.length ? '选择同一首歌的另一个项目；导入后两边保持同步。' : '还没有别的项目：先新建一个项目并导入这首歌的歌词。'}>
                <Select value={sourceId} onChange={(e) => setSourceId(e.target.value)} disabled={!others.length}
                  aria-label="从其他项目导入歌词">
                  <option value="">选择项目…</option>
                  {others.map((p: ProjectListItem) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </Select>
              </Field>
              {project.lyrics.lines.length ? (
                <ConfirmButton variant="primary" disabled={!sourceId} loading={busy} question="替换当前歌词？" confirmLabel="导入"
                  onConfirm={() => void doImport()}>
                  导入并同步
                </ConfirmButton>
              ) : (
                <Button variant="primary" disabled={!sourceId} loading={busy} onClick={() => doImport()}>
                  导入并同步
                </Button>
              )}
            </div>
            {project.lyrics.lines.length > 0 && (
              <p className="text-xs text-subtle">当前歌词会被来源项目的歌词替换（文字、读音、翻译、设置与行时间）；来源没有行时间时保留本项目的时间。</p>
            )}
          </div>
        )}
      </CardBody>
    </Card>
  );
}
