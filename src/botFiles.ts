import requirementsTxt from '../capital_mt5_bot/requirements.txt?raw';
import envExample from '../capital_mt5_bot/.env.example?raw';
import configPy from '../capital_mt5_bot/config.py?raw';
import newsFilterPy from '../capital_mt5_bot/news_filter.py?raw';
import mt5ConnectorPy from '../capital_mt5_bot/mt5_connector.py?raw';
import featuresPy from '../capital_mt5_bot/features.py?raw';
import modelPy from '../capital_mt5_bot/model.py?raw';
import riskAndExecutionPy from '../capital_mt5_bot/risk_and_execution.py?raw';
import tradingWorkerPy from '../capital_mt5_bot/trading_worker.py?raw';
import guiAppPy from '../capital_mt5_bot/gui_app.py?raw';
import mainPy from '../capital_mt5_bot/main.py?raw';

export interface BotFileEntry {
  id: string;
  filename: string;
  role: string;
  category: 'Configuration' | 'Broker & Macro' | 'Quantitative ML' | 'Execution & UI';
  summary: string;
  content: string;
}

export const BOT_FILES: BotFileEntry[] = [
  {
    id: 'requirements',
    filename: 'requirements.txt',
    role: 'Python 3.12 Package Manifest',
    category: 'Configuration',
    summary: 'Pins MetaTrader5, LightGBM, scikit-learn, ta, pandas, numpy, requests, and python-dotenv.',
    content: requirementsTxt,
  },
  {
    id: 'env',
    filename: '.env.example',
    role: 'Environment Configuration Template',
    category: 'Configuration',
    summary: 'Defines Capital.com MT5 login, server, terminal path, symbols, risk caps, and news buffer.',
    content: envExample,
  },
  {
    id: 'config',
    filename: 'config.py',
    role: 'Settings, Timeframes & Magic Hash',
    category: 'Configuration',
    summary: 'Validates .env parameters, maps M1..D1 timeframes, and generates deterministic per-symbol MAGIC_NUMBERs.',
    content: configPy,
  },
  {
    id: 'news_filter',
    filename: 'news_filter.py',
    role: 'Economic Calendar Blackout Filter',
    category: 'Broker & Macro',
    summary: 'Thread-safe ForexFactory weekly feed cache with offline disk fallback and GOLD/XAUUSD/CFD currency mapping.',
    content: newsFilterPy,
  },
  {
    id: 'mt5_connector',
    filename: 'mt5_connector.py',
    role: 'Thread-Safe MT5 IPC Client',
    category: 'Broker & Macro',
    summary: 'RLock-synchronized MetaTrader 5 wrapper with Capital.com symbol discovery, alias resolution, and pip scaling.',
    content: mt5ConnectorPy,
  },
  {
    id: 'features',
    filename: 'features.py',
    role: 'Stationary Feature Pipeline',
    category: 'Quantitative ML',
    summary: 'Computes log returns, normalized ATR, RSI, price-normalized MACD histogram, Bollinger width, volatility, and cyclical time.',
    content: featuresPy,
  },
  {
    id: 'model',
    filename: 'model.py',
    role: 'Triple Barrier LightGBM Engine',
    category: 'Quantitative ML',
    summary: 'Labels 2:1 ATR Triple Barriers, runs purged 5-fold walk-forward validation, and enforces a 0.60 probability threshold.',
    content: modelPy,
  },
  {
    id: 'risk_and_execution',
    filename: 'risk_and_execution.py',
    role: 'Risk Sizing & Trailing Manager',
    category: 'Execution & UI',
    summary: 'ATR equity risk sizing, pre-trade safety gates, FOK/IOC/RETURN execution, isolated closing, and breakeven + ATR trailing.',
    content: riskAndExecutionPy,
  },
  {
    id: 'trading_worker',
    filename: 'trading_worker.py',
    role: 'Per-Window Background Worker',
    category: 'Execution & UI',
    summary: 'Runs 12-second trailing stop loops and closed-candle ML inference in an isolated daemon thread with a log queue.',
    content: tradingWorkerPy,
  },
  {
    id: 'gui_app',
    filename: 'gui_app.py',
    role: 'Multi-Window Tkinter Workstation',
    category: 'Execution & UI',
    summary: 'Independent Toplevel trading windows with pair/timeframe locks, DEMO/LIVE badge, duplicate-pair guard, and log console.',
    content: guiAppPy,
  },
  {
    id: 'main',
    filename: 'main.py',
    role: 'Application Entrypoint',
    category: 'Execution & UI',
    summary: 'Initializes MT5 IPC, warms news cache, launches the first TradingWindow, and handles clean shutdown.',
    content: mainPy,
  },
];
