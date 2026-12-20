import { describe, expect, it } from 'vitest';
import type { CapturePageData } from '../types/scanflow';
import { patchBubbleInDraft, resolveDraftSync } from './BubbleEditorView';

const makePage = (idx: number, translation: string): CapturePageData => ({
  page_idx: idx,
  filename: `page_${idx + 1}.jpg`,
  bubbles: [
    {
      bubble_box: [0, 0, 100, 100],
      text: 'Hello',
      translation,
    },
  ],
});

describe('BubbleEditorView draft helpers', () => {
  it('preserves dirty draft when props update on the same chapter folder', () => {
    const dirtyDraft = [makePage(0, 'تعديل المستخدم')];
    const sseUpdate = [makePage(0, 'ترجمة قديمة')];

    const res = resolveDraftSync({
      currentFolder: 'chapter_1',
      nextFolder: 'chapter_1',
      isDirty: true,
      currentDraft: dirtyDraft,
      nextSourcePages: sseUpdate,
    });

    expect(res.didReset).toBe(false);
    expect(res.dirty).toBe(true);
    expect(res.pagesDraft[0].bubbles[0].translation).toBe('تعديل المستخدم');
  });

  it('resets draft when switching chapter folders even if dirty', () => {
    const dirtyDraft = [makePage(0, 'تعديل قديم')];
    const nextChapter = [makePage(0, 'فصل جديد')];

    const res = resolveDraftSync({
      currentFolder: 'chapter_1',
      nextFolder: 'chapter_2',
      isDirty: true,
      currentDraft: dirtyDraft,
      nextSourcePages: nextChapter,
    });

    expect(res.didReset).toBe(true);
    expect(res.dirty).toBe(false);
    expect(res.pagesDraft[0].bubbles[0].translation).toBe('فصل جديد');
  });

  it('resets draft when clean and props update on the same folder', () => {
    const cleanDraft = [makePage(0, 'قديم')];
    const sseUpdate = [makePage(0, 'جديد')];

    const res = resolveDraftSync({
      currentFolder: 'chapter_1',
      nextFolder: 'chapter_1',
      isDirty: false,
      currentDraft: cleanDraft,
      nextSourcePages: sseUpdate,
    });

    expect(res.didReset).toBe(true);
    expect(res.dirty).toBe(false);
    expect(res.pagesDraft[0].bubbles[0].translation).toBe('جديد');
  });

  it('initializes missing page entry when patching a sparse draft', () => {
    const updated = patchBubbleInDraft([], 2, 0, { translation: 'مرحبا' }, [
      { filename: '001.jpg', url: '/1.jpg' },
      { filename: '002.jpg', url: '/2.jpg' },
      { filename: '003.jpg', url: '/3.jpg' },
    ]);

    expect(updated).toHaveLength(3);
    expect(updated[2].filename).toBe('003.jpg');
    expect(updated[2].bubbles).toEqual([]);
  });

  it('does not stamp edited_by user when toggling needs_review alone, but does when editing content', () => {
    const pages = [makePage(0, 'قديم')];

    const flagged = patchBubbleInDraft(pages, 0, 0, { needs_review: true });
    expect(flagged[0].bubbles[0].needs_review).toBe(true);
    expect(flagged[0].bubbles[0].edited_by).toBeUndefined();

    const edited = patchBubbleInDraft(flagged, 0, 0, { translation: 'جديد' });
    expect(edited[0].bubbles[0].translation).toBe('جديد');
    expect(edited[0].bubbles[0].edited_by).toBe('user');
  });
});
