import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { StylePanel } from '@/components/karaoke/StylePanel';
import { ReadingsCard } from '@/pages/enhance/Readings';
import { useApp } from '@/store/app';
import { fixturePV, mockApi, renderUI } from '@/test/helpers';
import { defaultStyle } from '@/test/style';

beforeEach(() => localStorage.clear());

describe('mixed ruby & Western word editing', () => {
  it('EditReadingDialog supports Western words, mixed script, custom ruby_text, and align_mode', async () => {
    const pv = fixturePV();
    const ln = pv.project.lyrics.lines[0];
    ln.segments = [
      {
        id: 's-lat',
        surface: 'étoile',
        reading: 'etoile',
        lang: 'en',
        units: [{ id: 'u-lat', reading: 'etoile', surface: 'étoile', flags: [] }],
        reading_source: 'rule',
        confirmed: false,
        uncertain: false,
        candidates: [],
        note: '',
      },
      ...ln.segments,
    ];
    ln.text = ln.segments.map((s) => s.surface).join('');
    useApp.setState({ pid: pv.project.id, pv });

    const api = mockApi({
      [`PUT /api/projects/${pv.project.id}/lines/${ln.id}/segments/s-lat`]: () => pv,
    });

    renderUI(<ReadingsCard />);
    await userEvent.click(await screen.findByRole('button', { name: /^étoile/ }));
    const dialog = await screen.findByRole('dialog', { name: /修改读音：étoile/ });

    // Replace reading with katakana -> shows align_mode selector
    const readingInput = within(dialog).getByRole('textbox', { name: /读音（用于声学对齐）/ });
    await userEvent.clear(readingInput);
    await userEvent.type(readingInput, 'エトワール');

    expect(within(dialog).getByRole('radiogroup', { name: '西文对齐方式' })).toBeInTheDocument();
    expect(within(dialog).getByRole('radiogroup', { name: '字幕注音' })).toBeInTheDocument();
    expect(within(dialog).getByRole('radiogroup', { name: '注音文字' })).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole('radio', { name: '按假名音拍' }));
    await userEvent.click(within(dialog).getByRole('radio', { name: '显示' }));
    await userEvent.click(within(dialog).getByRole('radio', { name: '罗马音' }));
    await userEvent.type(within(dialog).getByRole('textbox', { name: /自定义字幕注音/ }), 'etowāru');
    await userEvent.click(within(dialog).getByRole('button', { name: '保存' }));

    await waitFor(() => expect(api.find('PUT', '/segments/s-lat')).toHaveLength(1));
    expect(api.find('PUT', '/segments/s-lat')[0].body).toMatchObject({
      reading: 'エトワール',
      ruby: 'show',
      ruby_script: 'romaji',
      ruby_text: 'etowāru',
      align_mode: 'kana',
    });
  });

  it('StylePanel allows selecting mixed ruby script and multi-target options', async () => {
    const style = defaultStyle();
    style.ruby.script = 'hiragana';
    style.ruby.target = 'kanji';
    const onChange = vi.fn();
    mockApi({ 'GET /api/karaoke/styles': () => [] });

    renderUI(<StylePanel style={style} fonts={[]} defaultFont="sans" onChange={onChange} />);
    await userEvent.click(screen.getByRole('tab', { name: /注音/ }));
    await userEvent.click(screen.getByRole('radio', { name: '混合' }));
    await userEvent.click(screen.getByRole('button', { name: '西文' }));

    const calls = onChange.mock.calls.map((c) => c[0]);
    expect(calls.some((s) => s.ruby.script === 'mixed')).toBe(true);
    expect(calls.some((s) => Array.isArray(s.ruby.targets) && s.ruby.targets.includes('latin'))).toBe(true);
  });
});
