import { describe, expect, it } from 'vitest';
import type { CaptureDetail, CaptureSummary } from '../types/scanflow';
import { decideAutoAllAction, inspectChapterForAutoAll } from './pipelinePreflight';

const makeSummary = (overrides: Partial<CaptureSummary> = {}): CaptureSummary => ({
  folder: 'ch_1',
  title: 'Chapter 1',
  series: 'Test Series',
  chapter: '1',
  url: 'https://example.test/ch1',
  lang: 'kr',
  image_count: 10,
  has_prepared: false,
  has_ocr: false,
  has_translation: false,
  has_typeset: false,
  in_dataset: false,
  cover_url: '',
  ...overrides,
});

const makeDetail = (overrides: Partial<CaptureDetail> = {}): CaptureDetail => ({
  ok: true,
  folder: 'ch_1',
  title: 'Chapter 1',
  url: 'https://example.test/ch1',
  lang: 'kr',
  using_prepared: false,
  images: Array.from({ length: 10 }, (_, i) => ({
    filename: `${String(i + 1).padStart(3, '0')}.png`,
    url: `/captures/ch_1/${i + 1}.png`,
  })),
  ocr_pages: [],
  translated_pages: [],
  ...overrides,
});

describe('pipelinePreflight', () => {
  it('runs immediately for a clean chapter', () => {
    const info = inspectChapterForAutoAll(makeSummary(), makeDetail());
    expect(info.state).toBe('clean');
    expect(decideAutoAllAction(info)).toBe('run_immediately');
  });

  it('prompts choice for partial OCR-only chapter', () => {
    const detail = makeDetail({
      ocr_pages: [
        {
          page_idx: 0,
          filename: '001.png',
          bubbles: [{ bubble_box: [0, 0, 10, 10], text: '안녕', translation: '' }],
        },
      ],
    });
    const info = inspectChapterForAutoAll(makeSummary({ has_ocr: true }), detail);
    expect(info.state).toBe('partial');
    expect(info.ocrBubbleCount).toBe(1);
    expect(info.translatedBubbleCount).toBe(0);
    expect(decideAutoAllAction(info)).toBe('prompt_choice');
  });

  it('prompts choice when prev_translated_bubbles exist even if current pages are empty', () => {
    const info = inspectChapterForAutoAll(
      makeSummary({ has_prev_translations: true }),
      makeDetail({ has_prev_translations: true })
    );
    expect(info.state).toBe('partial');
    expect(decideAutoAllAction(info)).toBe('prompt_choice');
  });

  it('detects completed chapter and counts manual user edits', () => {
    const detail = makeDetail({
      images: Array.from({ length: 10 }, (_, i) => ({
        filename: `${String(i + 1).padStart(3, '0')}.png`,
        url: `/captures/ch_1/${i + 1}.png`,
        translated_url: i < 9 ? `/captures/ch_1/translated/${i + 1}_ar.png` : undefined,
      })),
      translated_pages: [
        {
          page_idx: 0,
          filename: '001.png',
          bubbles: [
            {
              bubble_box: [0, 0, 10, 10],
              text: '안녕',
              translation: 'مرحبا',
              edited_by: 'user',
            },
            {
              bubble_box: [10, 10, 20, 20],
              text: '세계',
              translation: 'عالم',
            },
          ],
        },
      ],
    });
    const info = inspectChapterForAutoAll(makeSummary({ has_typeset: true }), detail);
    expect(info.state).toBe('completed');
    expect(info.translatedPagesCount).toBe(9);
    expect(info.manualEditCount).toBe(1);
    expect(decideAutoAllAction(info)).toBe('prompt_choice');
  });

  it('falls back safely to summary flags when detail is unavailable', () => {
    const clean = inspectChapterForAutoAll(makeSummary());
    expect(decideAutoAllAction(clean)).toBe('run_immediately');

    const partial = inspectChapterForAutoAll(makeSummary({ has_ocr: true, pipeline_state: 'partial' }));
    expect(partial.state).toBe('partial');
    expect(decideAutoAllAction(partial)).toBe('prompt_choice');

    const completed = inspectChapterForAutoAll(
      makeSummary({ has_typeset: true, read_confirmed_at: 1700000000 })
    );
    expect(completed.state).toBe('completed');
    expect(decideAutoAllAction(completed)).toBe('prompt_choice');
  });
});
