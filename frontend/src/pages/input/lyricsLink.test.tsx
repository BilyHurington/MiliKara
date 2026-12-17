// 共享歌词: importing another project's lyrics, auto-sync, the toggle and unlinking.

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { fixturePV, mockApi, renderUI, seedStore } from '@/test/helpers';
import type { LyricsLink, ProjectView } from '@/lib/types';
import { useApp } from '@/store/app';
import { LyricsLinkCard } from './LyricsLinkCard';

function withLink(link: Partial<LyricsLink> | null): ProjectView {
  const pv = fixturePV();
  pv.view.lyrics_link = link === null ? null : {
    project_id: 'src', name: '原版', auto: true, with_times: true, synced_at: '2026-12-13T12:00:00+00:00',
    lines: 4, readings: 4, translations: 0, timed: 4, missing: false, stale: false, ...link,
  };
  seedStore('input', pv);
  return pv;
}

describe('LyricsLinkCard', () => {
  it('imports the chosen project and shows the report', async () => {
    const before = withLink(null);
    const after = structuredClone(before);
    after.view.lyrics_link = {
      project_id: 'src', name: '原版', auto: true, with_times: true, synced_at: 'now', lines: 4, readings: 4,
      translations: 1, timed: 4, missing: false, stale: false,
    };
    after.report = { changed: true, added: 0, updated: 4, kept_local: 0, lines: 4, readings: 4, messages: [] };
    const list = [
      { id: 'proj', name: 'proj', mode: 'lrc', updated: 'x' },
      { id: 'src', name: '原版', mode: 'plain', updated: 'x' },
    ];
    const api = mockApi({ 'GET /api/projects': () => list, 'POST /api/projects/proj/lyrics/from-project': () => after });
    renderUI(<LyricsLinkCard />);

    const select = await waitFor(() => {
      const el = screen.getByLabelText('从其他项目导入歌词') as HTMLSelectElement;
      expect(el.disabled).toBe(false);
      return el;
    });
    await userEvent.selectOptions(select, 'src');
    await userEvent.click(screen.getByRole('button', { name: '导入并同步' }));
    await userEvent.click(screen.getByRole('button', { name: '导入' }));  // 二次确认
    await waitFor(() => expect(api.find('POST', '/api/projects/proj/lyrics/from-project')).toHaveLength(1));
    expect(api.find('POST', '/api/projects/proj/lyrics/from-project')[0].body).toEqual({ source_id: 'src' });
    expect(await screen.findByText('原版')).toBeInTheDocument();
    expect(useApp.getState().toasts.at(-1)).toMatchObject({ kind: 'ok', title: '已导入歌词', body: '更新 4 行' });
  });

  it('syncs by itself when the source changed, and says so', async () => {
    const before = withLink({ stale: true });
    const after = structuredClone(before);
    after.view.lyrics_link = { ...before.view.lyrics_link!, stale: false };
    after.report = { changed: true, added: 1, updated: 0, kept_local: 0, lines: 5, readings: 4, messages: [] };
    const api = mockApi({ 'GET /api/projects': () => [], 'POST /api/projects/proj/lyrics/sync': () => after });
    renderUI(<LyricsLinkCard />);

    await waitFor(() => expect(api.find('POST', '/api/projects/proj/lyrics/sync')).toHaveLength(1));
    expect(await screen.findByText('已同步')).toBeInTheDocument();
    expect(useApp.getState().toasts.at(-1)).toMatchObject({ kind: 'ok', title: '已从《原版》同步歌词' });
  });

  it('does not sync by itself when auto is off', async () => {
    withLink({ stale: true, auto: false });
    const api = mockApi({ 'GET /api/projects': () => [] });
    renderUI(<LyricsLinkCard />);
    expect(await screen.findByText('待同步')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '立即同步' })).toBeEnabled();
    expect(api.find('POST', '/api/projects/proj/lyrics/sync')).toHaveLength(0);
  });

  it('turns the shared timeline off without a sync', async () => {
    const before = withLink({});
    const after = structuredClone(before);
    after.view.lyrics_link = { ...before.view.lyrics_link!, with_times: false };
    const api = mockApi({
      'GET /api/projects': () => [],
      'PATCH /api/projects/proj/lyrics/link': () => after,
    });
    renderUI(<LyricsLinkCard />);

    await userEvent.click(screen.getByRole('switch', { name: '同步行时间与锚点' }));
    await waitFor(() => expect(api.find('PATCH', '/api/projects/proj/lyrics/link')).toHaveLength(1));
    expect(api.find('PATCH', '/api/projects/proj/lyrics/link')[0].body).toEqual({ with_times: false });
    expect(api.find('POST', '/api/projects/proj/lyrics/sync')).toHaveLength(0);
    expect(await screen.findByRole('switch', { name: '同步行时间与锚点' })).not.toBeChecked();
  });

  it('pulls the times in when the shared timeline is switched back on', async () => {
    const before = withLink({ with_times: false });
    const after = structuredClone(before);
    after.view.lyrics_link = { ...before.view.lyrics_link!, with_times: true };
    after.report = { changed: true, added: 0, updated: 4, kept_local: 0, lines: 4, readings: 4, timed: 4, messages: [] };
    const api = mockApi({
      'GET /api/projects': () => [],
      'PATCH /api/projects/proj/lyrics/link': () => after,
      'POST /api/projects/proj/lyrics/sync': () => after,
    });
    renderUI(<LyricsLinkCard />);

    await userEvent.click(screen.getByRole('switch', { name: '同步行时间与锚点' }));
    await waitFor(() => expect(api.find('POST', '/api/projects/proj/lyrics/sync')).toHaveLength(1));
    expect(api.find('PATCH', '/api/projects/proj/lyrics/link')[0].body).toEqual({ with_times: true });
  });

  it('toggles auto-sync and unlinks', async () => {
    const before = withLink({});
    const api = mockApi({
      'GET /api/projects': () => [],
      'PATCH /api/projects/proj/lyrics/link': () => {
        const p = structuredClone(before);
        p.view.lyrics_link = { ...before.view.lyrics_link!, auto: false };
        return p;
      },
      'DELETE /api/projects/proj/lyrics/link': () => {
        const p = structuredClone(before);
        p.view.lyrics_link = null;
        return p;
      },
    });
    renderUI(<LyricsLinkCard />);

    await userEvent.click(screen.getByRole('switch', { name: '源项目改动时自动同步' }));
    await waitFor(() => expect(api.find('PATCH', '/api/projects/proj/lyrics/link')).toHaveLength(1));
    expect(api.find('PATCH', '/api/projects/proj/lyrics/link')[0].body).toEqual({ auto: false });

    await userEvent.click(screen.getByRole('button', { name: '解除关联' }));
    await userEvent.click(screen.getByRole('button', { name: '解除' }));
    await waitFor(() => expect(api.find('DELETE', '/api/projects/proj/lyrics/link')).toHaveLength(1));
    expect(await screen.findByLabelText('从其他项目导入歌词')).toBeInTheDocument();
  });
});
