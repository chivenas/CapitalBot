import { useMemo, useState } from 'react';
import {
  Check,
  Copy,
  Download,
  FileCode2,
  FolderOpen,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  Square,
  Play,
} from 'lucide-react';
import { BOT_FILES, type BotFileEntry } from './botFiles';

type ActiveSection = 'codebase' | 'architecture' | 'setup' | 'preview';

interface MockWindowState {
  id: number;
  symbol: string;
  timeframe: string;
  status: 'STOPPED / ENDED FOR DAY' | 'TRAINING MODEL...' | 'ACTIVE - TRADING';
  spreadPips: number;
  openPnl: number;
  hasOpenTrade: boolean;
  magic: number;
  logs: string[];
}

const SYMBOLS = ['EURUSD', 'GBPUSD', 'USDJPY', 'GOLD', 'XAUUSD', 'AUDUSD', 'USDCAD', 'EURJPY'];
const TIMEFRAMES = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];

function computeDeterministicMagic(symbol: string): number {
  const canonical = symbol === 'GOLD' ? 'XAUUSD' : symbol;
  let hash = 2166136261;
  for (let i = 0; i < canonical.length; i += 1) {
    hash ^= canonical.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return 20000000 + (Math.abs(hash) % 900000);
}

const SETUP_STEPS = [
  {
    step: '01. Create a Capital.com MT5 Sub-Account',
    details:
      'Log in to your Capital.com web dashboard, navigate to Settings -> My Accounts -> Add Account, and select MetaTrader 5 (start with Demo before creating a Live MT5 account). Note your MT5 numeric Login ID, Password, and Server name (CapitalCom-Demo or CapitalCom-Live).',
  },
  {
    step: '02. Install Capital.com MetaTrader 5 Desktop Terminal',
    details:
      'Download the official Capital.com MT5 Windows installer from your Capital.com dashboard or platform download section and install it to C:\\Program Files\\MetaTrader 5\\terminal64.exe. Log in once manually to verify Market Watch symbols (such as EURUSD, GOLD, or XAUUSD) are visible.',
  },
  {
    step: '03. Enable Algo Trading in MetaTrader 5',
    details:
      'In the MT5 desktop toolbar, click Algo Trading so the icon turns green. Also open Tools -> Options -> Expert Advisors, enable "Allow algorithmic trading", and confirm automated trading is not restricted by your terminal profile.',
  },
  {
    step: '04. Create Python 3.12 Environment & Install Dependencies',
    details:
      'On Windows 64-bit with Python 3.12 installed, create a virtual environment and install packages inside the capital_mt5_bot folder: python -m venv .venv && .venv\\Scripts\\activate && pip install -r requirements.txt',
  },
  {
    step: '05. Configure .env Parameters',
    details:
      'Copy .env.example to .env and populate MT5_LOGIN, MT5_PASSWORD, MT5_SERVER, and MT5_PATH. Review risk controls: RISK_PER_TRADE_PCT=1.0, MAX_SPREAD_PIPS=2.5, MAX_TOTAL_BOT_TRADES=4, MAX_DAILY_DRAWDOWN_PCT=3.0, and TRAILING_ATR_MULTIPLIER=1.2.',
  },
  {
    step: '06. Launch the Multi-Window Workstation',
    details:
      'Keep the Capital.com MT5 terminal running on Windows, then run python main.py. Verify the DEMO badge in the top bar, click START TRADING to train and run the selected instrument, or click + New Trading Window to run additional pairs side by side.',
  },
];

const RISK_RULES = [
  {
    control: 'Thread-Safe MT5 IPC',
    implementation: 'mt5_connector.py',
    rule: 'Every MetaTrader5 API call is wrapped in threading.RLock() so concurrent Tkinter windows never collide.',
  },
  {
    control: 'Magic Number Isolation',
    implementation: 'config.py',
    rule: 'Deterministic 20_xxx_xxx Magic Number per canonical symbol ensures each window tracks and closes only its own trades.',
  },
  {
    control: 'Duplicate Pair Guard',
    implementation: 'gui_app.py',
    rule: 'Prevents two open windows from simultaneously trading the same canonical symbol (e.g., GOLD and XAUUSD).',
  },
  {
    control: 'Triple Barrier + WF-OOS',
    implementation: 'model.py',
    rule: 'LightGBM 3-class classifier labeled on 2.0*ATR TP / 1.0*ATR SL / 12-bar horizon, validated via purged 5-fold walk-forward.',
  },
  {
    control: 'High-Impact News Blackout',
    implementation: 'news_filter.py',
    rule: 'Caches weekly calendar feed with offline fallback; blocks entries +/-30 minutes around High-Impact currency events.',
  },
  {
    control: 'ATR Position Sizing & Trail',
    implementation: 'risk_and_execution.py',
    rule: 'Sizes lots via tick value so 1.0*ATR SL equals 1.0% equity risk; moves to breakeven at +1.0*ATR and trails at 1.2*ATR.',
  },
];

export default function App() {
  const [section, setSection] = useState<ActiveSection>('codebase');
  const [selectedFileId, setSelectedFileId] = useState<string>(BOT_FILES[0].id);
  const [searchQuery, setSearchQuery] = useState('');
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [bundleCopied, setBundleCopied] = useState(false);

  // Interactive Tkinter multi-window preview state
  const [previewAccountMode, setPreviewAccountMode] = useState<'DEMO' | 'LIVE'>('DEMO');
  const [previewWindows, setPreviewWindows] = useState<MockWindowState[]>([
    {
      id: 1,
      symbol: 'EURUSD',
      timeframe: 'M15',
      status: 'ACTIVE - TRADING',
      spreadPips: 0.7,
      openPnl: 42.6,
      hasOpenTrade: true,
      magic: computeDeterministicMagic('EURUSD'),
      logs: [
        '[14:15:02] WF-OOS (5 folds, 2880 bars) | Signals >= 60%: 114 | WinRate: 44.7% | Prec(B/S/M): 0.62/0.59/0.58 | PF: 1.62',
        '[14:30:01] Bar closed EURUSD M15 [14:15 UTC] -> BUY (P_buy=0.67, P_sell=0.11, P_hold=0.22)',
        '[14:30:01] BUY 0.42 EURUSD @ 1.08420 | SL=1.08180 TP=1.08900 | retcode=10009',
      ],
    },
    {
      id: 2,
      symbol: 'GOLD',
      timeframe: 'H1',
      status: 'STOPPED / ENDED FOR DAY',
      spreadPips: 1.9,
      openPnl: 0.0,
      hasOpenTrade: false,
      magic: computeDeterministicMagic('GOLD'),
      logs: [
        '[14:16:10] Initialized window worker for GOLD (H1) | Magic=20541928.',
        '[14:16:12] News status: Clear (Next: USD Non-Farm Payrolls in 1d)',
      ],
    },
  ]);
  const [endDialogWinId, setEndDialogWinId] = useState<number | null>(null);
  const [previewAlert, setPreviewAlert] = useState<string | null>(null);

  const filteredFiles = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return BOT_FILES;
    return BOT_FILES.filter(
      (f) =>
        f.filename.toLowerCase().includes(q) ||
        f.role.toLowerCase().includes(q) ||
        f.content.toLowerCase().includes(q),
    );
  }, [searchQuery]);

  const activeFile: BotFileEntry = useMemo(() => {
    return BOT_FILES.find((f) => f.id === selectedFileId) ?? BOT_FILES[0];
  }, [selectedFileId]);

  const activeLines = useMemo(() => activeFile.content.split('\n'), [activeFile]);

  const handleCopyFile = async (file: BotFileEntry) => {
    await navigator.clipboard.writeText(file.content);
    setCopiedId(file.id);
    setTimeout(() => setCopiedId((prev) => (prev === file.id ? null : prev)), 1800);
  };

  const handleDownloadFile = (file: BotFileEntry) => {
    const blob = new Blob([file.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = file.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const handleDownloadBundle = async () => {
    const combined = BOT_FILES.map(
      (f) =>
        `================================================================================\n` +
        `FILE: capital_mt5_bot/${f.filename}\n` +
        `ROLE: ${f.role}\n` +
        `================================================================================\n\n` +
        `${f.content.trimEnd()}\n`,
    ).join('\n');
    const blob = new Blob([combined], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'capital_mt5_bot_complete_bundle.txt';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setBundleCopied(true);
    setTimeout(() => setBundleCopied(false), 1800);
  };

  const handleSpawnPreviewWindow = () => {
    const used = new Set(previewWindows.map((w) => (w.symbol === 'GOLD' ? 'XAUUSD' : w.symbol)));
    const nextSym =
      SYMBOLS.find((s) => !used.has(s === 'GOLD' ? 'XAUUSD' : s)) ?? SYMBOLS[0];
    const nextId = Math.max(0, ...previewWindows.map((w) => w.id)) + 1;
    setPreviewWindows((prev) => [
      ...prev,
      {
        id: nextId,
        symbol: nextSym,
        timeframe: 'M15',
        status: 'STOPPED / ENDED FOR DAY',
        spreadPips: nextSym.includes('JPY') ? 1.1 : 0.9,
        openPnl: 0,
        hasOpenTrade: false,
        magic: computeDeterministicMagic(nextSym),
        logs: [
          `[Now] Initialized window worker for ${nextSym} (M15) | Magic=${computeDeterministicMagic(nextSym)}.`,
        ],
      },
    ]);
  };

  const handleUpdatePreviewPair = (winId: number, symbol: string, timeframe: string) => {
    setPreviewAlert(null);
    setPreviewWindows((prev) =>
      prev.map((w) => {
        if (w.id !== winId || w.status !== 'STOPPED / ENDED FOR DAY') return w;
        return {
          ...w,
          symbol,
          timeframe,
          magic: computeDeterministicMagic(symbol),
          logs: [...w.logs, `[Now] Switched instrument to ${symbol} (${timeframe}) | Magic=${computeDeterministicMagic(symbol)}.`],
        };
      }),
    );
  };

  const handleStartPreview = (winId: number) => {
    const target = previewWindows.find((w) => w.id === winId);
    if (!target) return;
    const targetCanon = target.symbol === 'GOLD' ? 'XAUUSD' : target.symbol;
    const conflict = previewWindows.find(
      (w) =>
        w.id !== winId &&
        (w.symbol === 'GOLD' ? 'XAUUSD' : w.symbol) === targetCanon &&
        w.status !== 'STOPPED / ENDED FOR DAY',
    );
    if (conflict) {
      setPreviewAlert(
        `Blocked: Window #${conflict.id} is already actively trading ${conflict.symbol} (canonical ${targetCanon}). Stop it first or choose another instrument.`,
      );
      return;
    }
    setPreviewAlert(null);
    setPreviewWindows((prev) =>
      prev.map((w) =>
        w.id === winId
          ? {
              ...w,
              status: 'ACTIVE - TRADING',
              logs: [
                ...w.logs,
                `[Now] Loaded lgbm_${w.symbol}_${w.timeframe}.pkl | WF-OOS PF: 1.54 | Signals >= 60% active.`,
              ],
            }
          : w,
      ),
    );
  };

  const handleRetrainPreview = (winId: number) => {
    setPreviewWindows((prev) =>
      prev.map((w) =>
        w.id === winId
          ? {
              ...w,
              logs: [
                ...w.logs,
                `[Now] Background retrain complete for ${w.symbol} ${w.timeframe} | 5-fold WF-OOS Prec(M)=0.61, PF=1.58.`,
              ],
            }
          : w,
      ),
    );
  };

  const handleConfirmEndPreview = (closeTrades: boolean) => {
    if (endDialogWinId === null) return;
    setPreviewWindows((prev) =>
      prev.map((w) => {
        if (w.id !== endDialogWinId) return w;
        return {
          ...w,
          status: 'STOPPED / ENDED FOR DAY',
          hasOpenTrade: closeTrades ? false : w.hasOpenTrade,
          openPnl: closeTrades ? 0 : w.openPnl,
          logs: [
            ...w.logs,
            closeTrades
              ? `[Now] END TRADING FOR THE DAY: Closed positions owned by Magic ${w.magic} on ${w.symbol}.`
              : `[Now] END TRADING FOR THE DAY: Halted new entries on ${w.symbol}; existing SL/TP preserved.`,
          ],
        };
      }),
    );
    setEndDialogWinId(null);
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      {/* Strict 3-Zone Top Bar Contract */}
      <header className="border-b border-slate-800 bg-slate-950/95 sticky top-0 z-30">
        <div className="max-w-[1440px] mx-auto px-6 py-4 flex items-center justify-between gap-8">
          <a
            href="#top"
            onClick={(e) => {
              e.preventDefault();
              setSection('codebase');
            }}
            className="text-lg font-bold tracking-tight text-slate-100 whitespace-nowrap shrink-0"
          >
            Capital MT5 Workstation
          </a>

          <nav className="flex items-center gap-6 text-sm font-medium text-slate-400">
            <button
              type="button"
              onClick={() => setSection('codebase')}
              className={`whitespace-nowrap shrink-0 transition-colors hover:text-slate-100 pb-0.5 border-b ${
                section === 'codebase'
                  ? 'text-slate-100 border-blue-500'
                  : 'border-transparent'
              }`}
            >
              Python Codebase
            </button>
            <button
              type="button"
              onClick={() => setSection('architecture')}
              className={`whitespace-nowrap shrink-0 transition-colors hover:text-slate-100 pb-0.5 border-b ${
                section === 'architecture'
                  ? 'text-slate-100 border-blue-500'
                  : 'border-transparent'
              }`}
            >
              Risk Architecture
            </button>
            <button
              type="button"
              onClick={() => setSection('setup')}
              className={`whitespace-nowrap shrink-0 transition-colors hover:text-slate-100 pb-0.5 border-b ${
                section === 'setup'
                  ? 'text-slate-100 border-blue-500'
                  : 'border-transparent'
              }`}
            >
              Capital.com Setup
            </button>
            <button
              type="button"
              onClick={() => setSection('preview')}
              className={`whitespace-nowrap shrink-0 transition-colors hover:text-slate-100 pb-0.5 border-b ${
                section === 'preview'
                  ? 'text-slate-100 border-blue-500'
                  : 'border-transparent'
              }`}
            >
              Tkinter Window Preview
            </button>
          </nav>

          <div className="shrink-0">
            <button
              type="button"
              onClick={handleDownloadBundle}
              className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-blue-600 hover:bg-blue-500 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
            >
              {bundleCopied ? <Check className="w-3.5 h-3.5" /> : <Download className="w-3.5 h-3.5" />}
              {bundleCopied ? 'Bundle Saved' : 'Download All Files'}
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-[1440px] w-full mx-auto px-6 py-6">
        {/* Compact Summary Header */}
        <div className="mb-6 pb-5 border-b border-slate-800/80 flex flex-col lg:flex-row lg:items-end justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-100 text-balance">
              Multi-Window Capital.com MetaTrader 5 Trading Bot (Python 3.12)
            </h1>
            <p className="mt-1.5 text-sm text-slate-400 max-w-3xl">
              Production-ready modular desktop workstation with RLock-protected MT5 IPC,
              LightGBM Triple Barrier inference, purged walk-forward validation, ForexFactory
              economic calendar filtering, and per-window Magic Number ATR trailing stops.
            </p>
          </div>
          <div className="flex items-center gap-3 text-xs text-slate-400 font-mono tabular-nums shrink-0">
            <span>{BOT_FILES.length} modules</span>
            <span aria-hidden="true">·</span>
            <span>Python 3.12 (Win64)</span>
            <span aria-hidden="true">·</span>
            <span>Zero TODOs</span>
          </div>
        </div>

        {/* SECTION 1: CODEBASE EXPLORER */}
        {section === 'codebase' && (
          <div className="grid grid-cols-1 lg:grid-cols-[280px_1fr] gap-6 items-start">
            {/* Sidebar File List */}
            <aside className="bg-slate-900 border border-slate-800 rounded-lg overflow-hidden">
              <div className="p-3 border-b border-slate-800">
                <label htmlFor="file-search" className="sr-only">
                  Search modules
                </label>
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    id="file-search"
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Filter files or symbols..."
                    className="w-full bg-slate-950 border border-slate-800 rounded-md pl-8 pr-3 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 focus:outline-none focus:border-blue-500"
                  />
                </div>
              </div>

              <div className="divide-y divide-slate-800/60 max-h-[680px] overflow-y-auto">
                {filteredFiles.length === 0 ? (
                  <div className="p-4 text-xs text-slate-400">
                    No files match "{searchQuery}".
                  </div>
                ) : (
                  filteredFiles.map((file) => {
                    const isSelected = file.id === activeFile.id;
                    const lineCount = file.content.split('\n').length;
                    return (
                      <button
                        key={file.id}
                        type="button"
                        onClick={() => setSelectedFileId(file.id)}
                        className={`w-full text-left px-3.5 py-2.5 transition-colors flex items-start justify-between gap-2 cursor-pointer ${
                          isSelected
                            ? 'bg-slate-800 text-slate-100'
                            : 'text-slate-300 hover:bg-slate-800/50'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 font-mono text-xs font-medium truncate">
                            <FileCode2 className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                            <span className="truncate">{file.filename}</span>
                          </div>
                          <div className="text-[11px] text-slate-400 mt-0.5 truncate">
                            {file.role}
                          </div>
                        </div>
                        <span className="text-[11px] font-mono tabular-nums text-slate-500 shrink-0">
                          {lineCount}L
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            </aside>

            {/* Code Viewport */}
            <section className="bg-slate-900 border border-slate-800 rounded-lg overflow-hidden min-w-0">
              <div className="px-4 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-sm font-semibold text-slate-100 font-mono">
                    <FolderOpen className="w-4 h-4 text-slate-400 shrink-0" />
                    <span className="truncate">capital_mt5_bot/{activeFile.filename}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
                    <span>{activeFile.category}</span>
                    <span aria-hidden="true">·</span>
                    <span>{activeFile.summary}</span>
                  </div>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => handleCopyFile(activeFile)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-200 bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                  >
                    {copiedId === activeFile.id ? (
                      <Check className="w-3.5 h-3.5 text-emerald-400" />
                    ) : (
                      <Copy className="w-3.5 h-3.5" />
                    )}
                    {copiedId === activeFile.id ? 'Copied' : 'Copy Code'}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDownloadFile(activeFile)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-200 bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                  >
                    <Download className="w-3.5 h-3.5" />
                    Save File
                  </button>
                </div>
              </div>

              <div className="bg-slate-950 overflow-x-auto max-h-[640px] overflow-y-auto">
                <table className="w-full border-collapse font-mono text-xs leading-relaxed">
                  <tbody>
                    {activeLines.map((line, idx) => (
                      <tr key={idx} className="hover:bg-slate-900/60">
                        <td className="select-none text-right text-slate-600 px-3 py-0.5 w-12 align-top tabular-nums border-r border-slate-900">
                          {idx + 1}
                        </td>
                        <td className="px-4 py-0.5 text-slate-200 whitespace-pre">{line}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        )}

        {/* SECTION 2: RISK & SYSTEM ARCHITECTURE */}
        {section === 'architecture' && (
          <div className="space-y-6">
            <div className="bg-slate-900 border border-slate-800 rounded-lg overflow-hidden">
              <div className="px-5 py-4 border-b border-slate-800">
                <h2 className="text-base font-semibold text-slate-100">
                  Engineered Safeguards & Quantitative Specifications
                </h2>
                <p className="text-xs text-slate-400 mt-1">
                  Every execution path enforces broker-accurate pip scaling, concurrency locking,
                  macroeconomic blackout filtering, and portfolio-wide drawdown limits.
                </p>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-sm">
                  <thead>
                    <tr className="border-b border-slate-800 text-xs font-semibold text-slate-400 bg-slate-950/60">
                      <th className="px-5 py-3">Subsystem</th>
                      <th className="px-5 py-3">Module</th>
                      <th className="px-5 py-3">Implementation Rule</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {RISK_RULES.map((item) => (
                      <tr key={item.control} className="hover:bg-slate-800/30">
                        <td className="px-5 py-3.5 font-medium text-slate-100 whitespace-nowrap">
                          {item.control}
                        </td>
                        <td className="px-5 py-3.5 font-mono text-xs text-blue-400 whitespace-nowrap">
                          <button
                            type="button"
                            onClick={() => {
                              const found = BOT_FILES.find((f) => f.filename === item.implementation);
                              if (found) {
                                setSelectedFileId(found.id);
                                setSection('codebase');
                              }
                            }}
                            className="hover:underline cursor-pointer"
                          >
                            {item.implementation}
                          </button>
                        </td>
                        <td className="px-5 py-3.5 text-slate-300 text-xs leading-relaxed">
                          {item.rule}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <div className="bg-slate-900 border border-slate-800 rounded-lg p-4">
                <div className="text-xs text-slate-400">Triple Barrier Ratio</div>
                <div className="mt-1 text-xl font-bold font-mono tabular-nums text-slate-100">
                  2.0 : 1.0 ATR
                </div>
                <div className="mt-1 text-xs text-slate-400">12-bar vertical horizon</div>
              </div>
              <div className="bg-slate-900 border border-slate-800 rounded-lg p-4">
                <div className="text-xs text-slate-400">Signal Confidence Gate</div>
                <div className="mt-1 text-xl font-bold font-mono tabular-nums text-slate-100">
                  &ge; 0.60
                </div>
                <div className="mt-1 text-xs text-slate-400">LightGBM class probability</div>
              </div>
              <div className="bg-slate-900 border border-slate-800 rounded-lg p-4">
                <div className="text-xs text-slate-400">Risk Per Trade / Max Open</div>
                <div className="mt-1 text-xl font-bold font-mono tabular-nums text-slate-100">
                  1.0% / 4 Max
                </div>
                <div className="mt-1 text-xs text-slate-400">3.0% daily drawdown cap</div>
              </div>
              <div className="bg-slate-900 border border-slate-800 rounded-lg p-4">
                <div className="text-xs text-slate-400">Trailing Stop Cadence</div>
                <div className="mt-1 text-xl font-bold font-mono tabular-nums text-slate-100">
                  12s · 1.2x ATR
                </div>
                <div className="mt-1 text-xs text-slate-400">Breakeven at +1.0 ATR</div>
              </div>
            </div>
          </div>
        )}

        {/* SECTION 3: CAPITAL.COM MT5 SETUP INSTRUCTIONS */}
        {section === 'setup' && (
          <div className="bg-slate-900 border border-slate-800 rounded-lg overflow-hidden">
            <div className="px-6 py-4 border-b border-slate-800">
              <h2 className="text-base font-semibold text-slate-100">
                Capital.com MetaTrader 5 Setup & Launch Instructions
              </h2>
              <p className="text-xs text-slate-400 mt-1">
                Follow these steps on Windows 64-bit before executing automated orders.
              </p>
            </div>
            <div className="divide-y divide-slate-800/80">
              {SETUP_STEPS.map((item) => (
                <div key={item.step} className="px-6 py-4">
                  <h3 className="text-sm font-semibold text-slate-100">{item.step}</h3>
                  <p className="mt-1.5 text-sm text-slate-300 leading-relaxed max-w-4xl">
                    {item.details}
                  </p>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* SECTION 4: INTERACTIVE TKINTER WORKSTATION PREVIEW */}
        {section === 'preview' && (
          <div className="space-y-4">
            <div className="bg-slate-900 border border-slate-800 rounded-lg px-5 py-3.5 flex flex-wrap items-center justify-between gap-4">
              <div className="text-xs text-slate-300">
                Interactive Desktop GUI Preview — test spawning independent pair windows,
                duplicate-symbol lock checks, and the End Trading For The Day dialog.
              </div>
              <div className="flex items-center gap-3">
                <span className="text-xs text-slate-400">Simulated Account Mode:</span>
                <div className="flex items-center gap-1 p-1 bg-slate-950 border border-slate-800 rounded-md">
                  <button
                    type="button"
                    onClick={() => setPreviewAccountMode('DEMO')}
                    className={`px-2.5 py-1 text-xs font-medium rounded transition-colors cursor-pointer ${
                      previewAccountMode === 'DEMO'
                        ? 'bg-emerald-600 text-white'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    DEMO
                  </button>
                  <button
                    type="button"
                    onClick={() => setPreviewAccountMode('LIVE')}
                    className={`px-2.5 py-1 text-xs font-medium rounded transition-colors cursor-pointer ${
                      previewAccountMode === 'LIVE'
                        ? 'bg-red-600 text-white'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    LIVE
                  </button>
                </div>
                <button
                  type="button"
                  onClick={handleSpawnPreviewWindow}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold bg-slate-800 hover:bg-slate-700 border border-slate-700 rounded-md text-slate-100 cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" />
                  New Trading Window
                </button>
              </div>
            </div>

            {previewAlert && (
              <div className="bg-amber-950/60 border border-amber-700/70 rounded-lg px-4 py-3 flex items-center justify-between gap-4 text-xs text-amber-200">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="w-4 h-4 shrink-0 text-amber-400" />
                  <span>{previewAlert}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setPreviewAlert(null)}
                  className="text-amber-300 hover:text-white font-medium cursor-pointer"
                >
                  Dismiss
                </button>
              </div>
            )}

            <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
              {previewWindows.map((win) => {
                const isStopped = win.status === 'STOPPED / ENDED FOR DAY';
                return (
                  <div
                    key={win.id}
                    className="bg-slate-900 border border-slate-700 rounded-lg overflow-hidden"
                  >
                    {/* Simulated Window Titlebar */}
                    <div className="px-4 py-2 bg-slate-950 border-b border-slate-800 flex items-center justify-between text-xs text-slate-400 font-mono">
                      <span>
                        Capital.com MT5 Bot — Window #{win.id} [{win.symbol}]
                      </span>
                      <span>Magic: {win.magic}</span>
                    </div>

                    {/* Top Controls Bar */}
                    <div className="p-4 border-b border-slate-800 flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-2">
                        <select
                          aria-label={`Window ${win.id} instrument`}
                          disabled={!isStopped}
                          value={win.symbol}
                          onChange={(e) =>
                            handleUpdatePreviewPair(win.id, e.target.value, win.timeframe)
                          }
                          className="bg-slate-800 border border-slate-700 rounded px-2.5 py-1 text-xs font-mono font-semibold text-slate-100 disabled:opacity-50"
                        >
                          {SYMBOLS.map((sym) => (
                            <option key={sym} value={sym}>
                              {sym}
                            </option>
                          ))}
                        </select>
                        <select
                          aria-label={`Window ${win.id} timeframe`}
                          disabled={!isStopped}
                          value={win.timeframe}
                          onChange={(e) =>
                            handleUpdatePreviewPair(win.id, win.symbol, e.target.value)
                          }
                          className="bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs font-mono font-semibold text-slate-100 disabled:opacity-50"
                        >
                          {TIMEFRAMES.map((tf) => (
                            <option key={tf} value={tf}>
                              {tf}
                            </option>
                          ))}
                        </select>
                      </div>

                      <span
                        className={`px-2.5 py-1 rounded text-[11px] font-mono font-bold text-white ${
                          previewAccountMode === 'DEMO' ? 'bg-emerald-600' : 'bg-red-600'
                        }`}
                      >
                        {previewAccountMode} ACCOUNT
                      </span>
                    </div>

                    {/* Status & Metrics */}
                    <div className="p-4 space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <span
                          className={`px-3 py-1 rounded text-xs font-semibold text-white ${
                            win.status === 'ACTIVE - TRADING' ? 'bg-emerald-600' : 'bg-slate-700'
                          }`}
                        >
                          {win.status}
                        </span>
                        <span className="text-xs font-mono tabular-nums text-slate-400">
                          Spread: {win.spreadPips.toFixed(1)} pips · News: Clear · P&amp;L:{' '}
                          <span
                            className={
                              win.openPnl > 0
                                ? 'text-emerald-400'
                                : win.openPnl < 0
                                  ? 'text-red-400'
                                  : 'text-slate-300'
                            }
                          >
                            {win.openPnl >= 0 ? '+' : ''}
                            {win.openPnl.toFixed(2)} USD
                          </span>
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          disabled={!isStopped}
                          onClick={() => handleStartPreview(win.id)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-white cursor-pointer"
                        >
                          <Play className="w-3.5 h-3.5" />
                          START TRADING
                        </button>
                        <button
                          type="button"
                          onClick={() => setEndDialogWinId(win.id)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold bg-red-600 hover:bg-red-500 text-white cursor-pointer"
                        >
                          <Square className="w-3.5 h-3.5" />
                          END TRADING FOR THE DAY
                        </button>
                        <button
                          type="button"
                          onClick={() => handleRetrainPreview(win.id)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold bg-blue-600 hover:bg-blue-500 text-white ml-auto cursor-pointer"
                        >
                          <RefreshCw className="w-3.5 h-3.5" />
                          Retrain Model Now
                        </button>
                      </div>

                      {/* Window Log Console */}
                      <div className="bg-slate-950 border border-slate-800 rounded p-3 font-mono text-[11px] text-slate-300 space-y-1 h-28 overflow-y-auto">
                        {win.logs.map((line, i) => (
                          <div key={i}>{line}</div>
                        ))}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </main>

      {/* End Trading Confirmation Modal */}
      {endDialogWinId !== null && (
        <div className="fixed inset-0 z-50 bg-slate-950/80 flex items-center justify-center p-4">
          <div className="bg-slate-900 border border-slate-700 rounded-lg max-w-md w-full p-5 space-y-4">
            <h3 className="text-base font-semibold text-slate-100">
              End Trading For The Day — Window #{endDialogWinId}
            </h3>
            <p className="text-xs text-slate-300 leading-relaxed">
              Choose whether to immediately close open positions owned by this window&apos;s Magic
              Number or halt new entries while leaving existing SL/TP orders active.
            </p>
            <div className="space-y-2">
              <button
                type="button"
                onClick={() => handleConfirmEndPreview(true)}
                className="w-full py-2 px-3 rounded text-xs font-semibold bg-red-600 hover:bg-red-500 text-white cursor-pointer"
              >
                Close Open Trade on This Pair &amp; Stop
              </button>
              <button
                type="button"
                onClick={() => handleConfirmEndPreview(false)}
                className="w-full py-2 px-3 rounded text-xs font-semibold bg-amber-600 hover:bg-amber-500 text-white cursor-pointer"
              >
                Stop New Trades Only &amp; Keep SL/TP
              </button>
              <button
                type="button"
                onClick={() => setEndDialogWinId(null)}
                className="w-full py-2 px-3 rounded text-xs font-medium bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
