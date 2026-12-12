import React from 'react';
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from 'lucide-react';
import type { ToastMessage } from '../types';

interface ToastContainerProps {
  toasts: ToastMessage[];
  onDismiss: (id: string) => void;
}

export const ToastContainer: React.FC<ToastContainerProps> = React.memo(({ toasts, onDismiss }) => {
  if (toasts.length === 0) return null;

  return (
    <div
      className="fixed top-16 right-4 sm:right-6 z-50 flex flex-col gap-2.5 w-[calc(100vw-2rem)] max-w-sm pointer-events-none"
      aria-live="polite"
    >
      {toasts.map((toast) => {
        const isError = toast.variant === 'error';
        const isWarning = toast.variant === 'warning';
        const isSuccess = toast.variant === 'success';

        const containerStyle = isError
          ? 'bg-[#0b0b0c] border-[#e5484d] text-[#ededed]'
          : isWarning
          ? 'bg-[#0b0b0c] border-[#d9a036] text-[#ededed]'
          : isSuccess
          ? 'bg-[#0b0b0c] border-[#4cc38a] text-[#ededed]'
          : 'bg-[#0b0b0c] border-[#3f3f46] text-[#ededed]';

        return (
          <div
            key={toast.id}
            role="status"
            className={`pointer-events-auto flex items-start gap-2.5 p-3 rounded border text-xs transition-colors ${containerStyle}`}
          >
            <div className="shrink-0 mt-0.5">
              {isError ? (
                <AlertCircle className="w-4 h-4 text-[#e5484d]" />
              ) : isWarning ? (
                <AlertTriangle className="w-4 h-4 text-[#d9a036]" />
              ) : isSuccess ? (
                <CheckCircle2 className="w-4 h-4 text-[#4cc38a]" />
              ) : (
                <Info className="w-4 h-4 text-[#ededed]" />
              )}
            </div>

            <div className="flex-1 min-w-0">
              <p className="font-semibold leading-snug text-[#ededed]">{toast.title}</p>
              {toast.detail && (
                <p className="mt-0.5 text-[11px] text-[#8e8e98] break-words leading-relaxed">
                  {toast.detail}
                </p>
              )}
            </div>

            <button
              type="button"
              onClick={() => onDismiss(toast.id)}
              aria-label="Dismiss notification"
              className="shrink-0 p-1 rounded text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
});
ToastContainer.displayName = 'ToastContainer';
