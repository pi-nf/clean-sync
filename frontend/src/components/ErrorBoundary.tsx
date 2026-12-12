import { Component, type ErrorInfo, type ReactNode } from 'react';
import { AlertCircle, RefreshCw } from 'lucide-react';

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  public state: State = {
    hasError: false,
    error: null,
  };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    console.error('ErrorBoundary caught an error:', error, errorInfo);
  }

  public render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-[#0b0b0c] text-[#ededed] flex items-center justify-center p-6 font-sans">
          <div className="max-w-md w-full bg-[#121214] border border-[#27272a] rounded p-6 text-center space-y-4">
            <div className="w-12 h-12 rounded bg-[#0b0b0c] border border-[#e5484d]/40 text-[#e5484d] flex items-center justify-center mx-auto">
              <AlertCircle className="w-6 h-6" />
            </div>
            <h2 className="text-base font-semibold text-[#ededed] tracking-tight">Something went wrong</h2>
            <p className="text-xs text-[#8e8e98] leading-relaxed font-mono bg-[#0b0b0c] p-3 rounded border border-[#27272a] text-left overflow-auto max-h-32">
              {this.state.error?.message || 'An unexpected error occurred during rendering.'}
            </p>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="inline-flex items-center space-x-2 px-5 py-2 rounded bg-[#ededed] hover:bg-white text-[#0b0b0c] border border-[#ededed] font-semibold text-xs transition-colors cursor-pointer"
            >
              <RefreshCw className="w-4 h-4" />
              <span>Reload Clean Sync</span>
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
