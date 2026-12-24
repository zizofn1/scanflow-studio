import { useEffect, type ReactNode } from 'react';
import { AlertTriangle, X } from 'lucide-react';

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  cancelLabel?: string;
  secondaryLabel?: string;
  secondaryVariant?: 'danger' | 'warning' | 'default';
  variant?: 'danger' | 'warning' | 'default';
  busy?: boolean;
  children?: ReactNode;
  onConfirm: () => void;
  onSecondary?: () => void;
  onCancel: () => void;
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = 'Confirmer',
  cancelLabel = 'Annuler',
  secondaryLabel,
  secondaryVariant = 'warning',
  variant = 'warning',
  busy = false,
  children,
  onConfirm,
  onSecondary,
  onCancel,
}: ConfirmDialogProps) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onCancel]);

  if (!open) return null;

  const variantClass = (v: 'danger' | 'warning' | 'default') =>
    v === 'danger'
      ? 'bg-rose-600 hover:bg-rose-500 text-white'
      : v === 'warning'
        ? 'bg-amber-600 hover:bg-amber-500 text-white'
        : 'bg-indigo-600 hover:bg-indigo-500 text-white';

  const confirmClasses = variantClass(variant);
  const secondaryClasses = variantClass(secondaryVariant);

  const iconClasses =
    variant === 'danger'
      ? 'text-rose-500 bg-rose-500/10'
      : 'text-amber-500 bg-amber-500/10';

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      onClick={onCancel}
      className="fixed inset-0 z-[70] bg-black/60 backdrop-blur-xs flex items-center justify-center p-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-[#2a3146] bg-white dark:bg-[#131722] shadow-2xl overflow-hidden"
      >
        <div className="px-5 py-4 flex items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className={`p-2 rounded-xl shrink-0 ${iconClasses}`}>
              <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            </div>
            <div className="space-y-1">
              <h2
                id="confirm-dialog-title"
                className="text-sm font-bold text-slate-900 dark:text-white"
              >
                {title}
              </h2>
              <p className="text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
                {description}
              </p>
              {children}
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label="Fermer"
            className="p-1 rounded-md text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 shrink-0"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="px-5 py-3 bg-slate-50 dark:bg-[#0f131f] border-t border-slate-200 dark:border-[#23293a] flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={onCancel}
            className="px-3.5 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-50"
          >
            {cancelLabel}
          </button>
          {secondaryLabel && onSecondary && (
            <button
              type="button"
              disabled={busy}
              onClick={onSecondary}
              className={`px-3.5 py-2 rounded-lg text-xs font-semibold transition-colors disabled:opacity-50 ${secondaryClasses}`}
            >
              {secondaryLabel}
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className={`px-3.5 py-2 rounded-lg text-xs font-semibold transition-colors disabled:opacity-50 ${confirmClasses}`}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
