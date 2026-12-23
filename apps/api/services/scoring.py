import pandas as pd
import numpy as np
from datetime import datetime, timezone

# ---- Pure pandas technical indicator implementations ----

def sma(series, length):
    return series.rolling(window=length).mean()

def ema(series, length):
    return series.ewm(span=length, adjust=False).mean()

# ... (other indicator functions) ...

def rsi(close, length=14):
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1/length, min_periods=length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/length, min_periods=length, adjust=False).mean()
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def cci(high, low, close, length=20):
    tp = (high + low + close) / 3.0
    tp_sma = sma(tp, length)
    mad = tp.rolling(window=length).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - tp_sma) / (0.015 * mad)

def macd(close, fast=12, slow=26, signal=9):
    fast_ema = ema(close, fast)
    slow_ema = ema(close, slow)
    macd_line = fast_ema - slow_ema
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


# ---- Scoring version (spec/capabilities/data-foundations-for-models.md section 2 rule 11) ----
# Written into every stock_score_daily row by the score_snapshot stage. Bump it BY HAND whenever a formula, weight,
# threshold, band or input definition of any score changes (including the first deployment of price adjustment to a
# database, since the technical series changes meaning for affected stocks). A new constant: no score value changes.
SCORING_VERSION = "scoring-v1"

# ---- Score weights (named constants; spec/agent.md 15.4) ----
# These are the weights the scoring code uses. Nothing else in the code base may re-type them: the Ask AI agent
# (agent/importance.py) imports them to order score rows by their weight in the score. Lifting them out of the functions
# changed no score value (verify_price_adjustment.py and verify_chat_blocks.py recompute stored scores from them).
#
# Overall score = Technical, Sentiment and Safety by holding period. When sentiment is "Not Available" the Technical and
# Safety weights are re-scaled to sum to 1 (compute_overall_score).
OVERALL_WEIGHTS = {
    'short': {'technical': 0.60, 'sentiment': 0.30, 'safety': 0.10},
    'medium': {'technical': 0.60, 'sentiment': 0.10, 'safety': 0.30},
    'long': {'technical': 0.60, 'sentiment': 0.05, 'safety': 0.35},
}

# Technical score = the nine indicator cells (CCI, MACD, RSI, each on the Daily, Weekly and Monthly chart). The three
# indicators are weighted equally. Inside each indicator a chart's score is divided by its divisor below (weight = 1 / divisor):
# Short Daily 1, Weekly 1, Monthly 1/4; Medium Daily 1/3, Weekly 1, Monthly 1; Long Daily 1/4, Weekly 1, Monthly 1. The three
# indicator sums are added and divided by TECHNICAL_DIVISOR (three times the sum of the chart weights), so the weights of the
# nine cells sum to 1. The divisors (not the reciprocals) are what the formulas use, so every score is bit-for-bit unchanged.
TECHNICAL_CHART_DIVISORS = {
    'short': {'D': 1.0, 'W': 1.0, 'M': 4.0},
    'medium': {'D': 3.0, 'W': 1.0, 'M': 1.0},
    'long': {'D': 4.0, 'W': 1.0, 'M': 1.0},
}
TECHNICAL_DIVISOR = {'short': 6.75, 'medium': 7.0, 'long': 6.75}
TECHNICAL_CHART_WEIGHTS = {p: {c: 1.0 / d for c, d in charts.items()} for p, charts in TECHNICAL_CHART_DIVISORS.items()}
TECHNICAL_INDICATORS = ('CCI', 'MACD', 'RSI')

# ---- Crossover and Decay Logic ----

def calculate_candles_since_crossover(indicator_series, signal_series):
    if len(indicator_series) < 2 or len(signal_series) < 2:
        return 0, 0
    
    diff = indicator_series - signal_series
    current_diff = diff.iloc[-1]
    if pd.isna(current_diff) or current_diff == 0:
        return 0, 0
    
    current_state = 1 if current_diff > 0 else -1
    age = 1
    
    for i in range(len(diff) - 2, -1, -1):
        prev_diff = diff.iloc[i]
        if pd.isna(prev_diff):
            break
        prev_state = 1 if prev_diff > 0 else -1
        if prev_state != current_state:
            break
        age += 1
        
    return current_state, age

def get_decay_score(state, age):
    if state == 0:
        return 0
    magnitude = max(100 - ((age - 1) * 10), 10)
    return magnitude if state == 1 else -magnitude

def compute_technical_scores(df_daily, df_weekly, df_monthly):
    """
    Computes technical scores for all three timeframes.
    DataFrames should have columns: ['open', 'high', 'low', 'close', 'volume']
    """
    # Ensure float64 dtype
    for df in [df_daily, df_weekly, df_monthly]:
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df[col] = df[col].astype('float64')

    # --- Daily ---
    cci_d_vals = cci(df_daily['high'], df_daily['low'], df_daily['close'], length=30)
    cci_sma_d = sma(cci_d_vals, 9)
    rsi_d_vals = rsi(df_daily['close'], 14)
    rsi_sma_d = sma(rsi_d_vals, 9)
    macd_d_line, macd_d_signal, _ = macd(df_daily['close'], 12, 26, 9)
    
    cci_state_d, cci_age_d = calculate_candles_since_crossover(cci_d_vals, cci_sma_d)
    rsi_state_d, rsi_age_d = calculate_candles_since_crossover(rsi_d_vals, rsi_sma_d)
    macd_state_d, macd_age_d = calculate_candles_since_crossover(macd_d_line, macd_d_signal)
    
    cci_d = get_decay_score(cci_state_d, cci_age_d)
    rsi_d = get_decay_score(rsi_state_d, rsi_age_d)
    macd_d_score = get_decay_score(macd_state_d, macd_age_d)

    # --- Weekly ---
    cci_w_vals = cci(df_weekly['high'], df_weekly['low'], df_weekly['close'], length=60)
    cci_sma_w = sma(cci_w_vals, 9)
    rsi_w_vals = rsi(df_weekly['close'], 14)
    rsi_sma_w = sma(rsi_w_vals, 9)
    macd_w_line, macd_w_signal, _ = macd(df_weekly['close'], 12, 26, 9)
    
    cci_state_w, cci_age_w = calculate_candles_since_crossover(cci_w_vals, cci_sma_w)
    rsi_state_w, rsi_age_w = calculate_candles_since_crossover(rsi_w_vals, rsi_sma_w)
    macd_state_w, macd_age_w = calculate_candles_since_crossover(macd_w_line, macd_w_signal)

    cci_w = get_decay_score(cci_state_w, cci_age_w)
    rsi_w = get_decay_score(rsi_state_w, rsi_age_w)
    macd_w_score = get_decay_score(macd_state_w, macd_age_w)

    # --- Monthly ---
    cci_m_vals = cci(df_monthly['high'], df_monthly['low'], df_monthly['close'], length=60)
    cci_sma_m = sma(cci_m_vals, 9)
    rsi_m_vals = rsi(df_monthly['close'], 14)
    rsi_sma_m = sma(rsi_m_vals, 9)
    macd_m_line, macd_m_signal, _ = macd(df_monthly['close'], 12, 26, 9)

    cci_state_m, cci_age_m = calculate_candles_since_crossover(cci_m_vals, cci_sma_m)
    rsi_state_m, rsi_age_m = calculate_candles_since_crossover(rsi_m_vals, rsi_sma_m)
    macd_state_m, macd_age_m = calculate_candles_since_crossover(macd_m_line, macd_m_signal)

    # Use 0 for any NaN scores (e.g. insufficient bars for CCI length)
    def safe_score(state, age):
        val = get_decay_score(state, age)
        return 0 if (val is None or (isinstance(val, float) and np.isnan(val))) else val

    cci_m = safe_score(cci_state_m, cci_age_m)
    rsi_m = safe_score(rsi_state_m, rsi_age_m)
    macd_m_score = safe_score(macd_state_m, macd_age_m)

    # --- Combine into Short / Medium / Long ---
    dv = TECHNICAL_CHART_DIVISORS
    short_raw = (
        (cci_d / dv['short']['D'] + cci_w / dv['short']['W'] + cci_m / dv['short']['M']) +
        (macd_d_score / dv['short']['D'] + macd_w_score / dv['short']['W'] + macd_m_score / dv['short']['M']) +
        (rsi_d / dv['short']['D'] + rsi_w / dv['short']['W'] + rsi_m / dv['short']['M'])
    ) / TECHNICAL_DIVISOR['short']
    
    medium_raw = (
        (cci_m / dv['medium']['M'] + cci_w / dv['medium']['W'] + cci_d / dv['medium']['D']) +
        (macd_m_score / dv['medium']['M'] + macd_w_score / dv['medium']['W'] + macd_d_score / dv['medium']['D']) +
        (rsi_m / dv['medium']['M'] + rsi_w / dv['medium']['W'] + rsi_d / dv['medium']['D'])
    ) / TECHNICAL_DIVISOR['medium']

    long_raw = (
        (cci_m / dv['long']['M'] + cci_w / dv['long']['W'] + cci_d / dv['long']['D']) +
        (macd_m_score / dv['long']['M'] + macd_w_score / dv['long']['W'] + macd_d_score / dv['long']['D']) +
        (rsi_m / dv['long']['M'] + rsi_w / dv['long']['W'] + rsi_d / dv['long']['D'])
    ) / TECHNICAL_DIVISOR['long']

    return {
        "short": min(max(short_raw, -100), 100),
        "medium": min(max(medium_raw, -100), 100),
        "long": min(max(long_raw, -100), 100)
    }

def compute_crossover_series(val_series, sma_series):
    n = len(val_series)
    scores = np.full(n, np.nan)
    
    diff = val_series - sma_series
    
    # We need at least 2 points to check for a crossover/state
    for i in range(1, n):
        current_diff = diff.iloc[i]
        if pd.isna(current_diff) or current_diff == 0:
            continue
            
        current_state = 1 if current_diff > 0 else -1
        age = 1
        
        # Traverse backward to find when state changed
        for j in range(i - 1, -1, -1):
            prev_diff = diff.iloc[j]
            if pd.isna(prev_diff):
                break
            prev_state = 1 if prev_diff > 0 else -1
            if prev_state != current_state:
                break
            age += 1
            
        scores[i] = get_decay_score(current_state, age)
        
    return pd.Series(scores, index=val_series.index)

def compute_historical_technical_scores(df_daily, df_weekly, df_monthly):
    """
    Computes technical scores for all dates in the historical timeline.
    DataFrames should have columns: ['open', 'high', 'low', 'close', 'volume', 'date']
    """
    # Ensure float64 dtype
    for df in [df_daily, df_weekly, df_monthly]:
        for col in ['open', 'high', 'low', 'close', 'volume']:
            df[col] = df[col].astype('float64')

    # --- Daily ---
    cci_d_vals = cci(df_daily['high'], df_daily['low'], df_daily['close'], length=30)
    cci_sma_d = sma(cci_d_vals, 9)
    rsi_d_vals = rsi(df_daily['close'], 14)
    rsi_sma_d = sma(rsi_d_vals, 9)
    macd_d_line, macd_d_signal, _ = macd(df_daily['close'], 12, 26, 9)
    
    cci_d_scores = compute_crossover_series(cci_d_vals, cci_sma_d)
    rsi_d_scores = compute_crossover_series(rsi_d_vals, rsi_sma_d)
    macd_d_scores = compute_crossover_series(macd_d_line, macd_d_signal)

    # --- Weekly ---
    cci_w_vals = cci(df_weekly['high'], df_weekly['low'], df_weekly['close'], length=60)
    cci_sma_w = sma(cci_w_vals, 9)
    rsi_w_vals = rsi(df_weekly['close'], 14)
    rsi_sma_w = sma(rsi_w_vals, 9)
    macd_w_line, macd_w_signal, _ = macd(df_weekly['close'], 12, 26, 9)
    
    cci_w_scores = compute_crossover_series(cci_w_vals, cci_sma_w)
    rsi_w_scores = compute_crossover_series(rsi_w_vals, rsi_sma_w)
    macd_w_scores = compute_crossover_series(macd_w_line, macd_w_signal)

    # --- Monthly ---
    cci_m_vals = cci(df_monthly['high'], df_monthly['low'], df_monthly['close'], length=60)
    cci_sma_m = sma(cci_m_vals, 9)
    rsi_m_vals = rsi(df_monthly['close'], 14)
    rsi_sma_m = sma(rsi_m_vals, 9)
    macd_m_line, macd_m_signal, _ = macd(df_monthly['close'], 12, 26, 9)

    cci_m_scores = compute_crossover_series(cci_m_vals, cci_sma_m)
    rsi_m_scores = compute_crossover_series(rsi_m_vals, rsi_sma_m)
    macd_m_scores = compute_crossover_series(macd_m_line, macd_m_signal)

    # --- Prepare Raw Indicator Data ---
    def create_indicator_records(df, cci_v, cci_s, rsi_v, rsi_s, macd_l, macd_s, tf):
        idf = pd.DataFrame({
            'date': df['date'],
            'timeframe': tf,
            'cci_value': cci_v.values,
            'cci_sma': cci_s.values,
            'cci_crossover': (cci_v - cci_s).values,
            'rsi_value': rsi_v.values,
            'rsi_sma': rsi_s.values,
            'rsi_crossover': (rsi_v - rsi_s).values,
            'macd_line': macd_l.values,
            'macd_signal': macd_s.values,
            'macd_crossover': (macd_l - macd_s).values
        })
        idf = idf.where(pd.notnull(idf), None)
        return idf.to_dict('records')

    ind_d = create_indicator_records(df_daily, cci_d_vals, cci_sma_d, rsi_d_vals, rsi_sma_d, macd_d_line, macd_d_signal, 'D')
    ind_w = create_indicator_records(df_weekly, cci_w_vals, cci_sma_w, rsi_w_vals, rsi_sma_w, macd_w_line, macd_w_signal, 'W')
    ind_m = create_indicator_records(df_monthly, cci_m_vals, cci_sma_m, rsi_m_vals, rsi_sma_m, macd_m_line, macd_m_signal, 'M')
    
    all_indicators = ind_d + ind_w + ind_m

    # Create DataFrames with Date column
    df_d = pd.DataFrame({
        'date': df_daily['date'],
        'cci_d': cci_d_scores.values,
        'rsi_d': rsi_d_scores.values,
        'macd_d': macd_d_scores.values
    }).sort_values('date')

    df_w = pd.DataFrame({
        'date': df_weekly['date'],
        'cci_w': cci_w_scores.values,
        'rsi_w': rsi_w_scores.values,
        'macd_w': macd_w_scores.values
    }).sort_values('date')

    df_m = pd.DataFrame({
        'date': df_monthly['date'],
        'cci_m': cci_m_scores.values,
        'rsi_m': rsi_m_scores.values,
        'macd_m': macd_m_scores.values
    }).sort_values('date')

    # Align Weekly and Monthly scores to Daily index using backward direction (last known weekly/monthly score)
    merged = pd.merge_asof(df_d, df_w, on='date', direction='backward')
    merged = pd.merge_asof(merged, df_m, on='date', direction='backward')

    # Fill NaN indicator scores with 0 so a missing monthly/weekly indicator
    # (e.g. CCI needs 69 monthly bars but stock only has 66) does not poison
    # the entire formula and produce NaN scores stored as 0 in the DB.
    score_cols = ['cci_d', 'rsi_d', 'macd_d', 'cci_w', 'rsi_w', 'macd_w', 'cci_m', 'rsi_m', 'macd_m']
    merged[score_cols] = merged[score_cols].fillna(0.0)

    # Combined Scores
    dv = TECHNICAL_CHART_DIVISORS
    short_raw = (
        (merged['cci_d'] / dv['short']['D'] + merged['cci_w'] / dv['short']['W'] + merged['cci_m'] / dv['short']['M']) +
        (merged['macd_d'] / dv['short']['D'] + merged['macd_w'] / dv['short']['W'] + merged['macd_m'] / dv['short']['M']) +
        (merged['rsi_d'] / dv['short']['D'] + merged['rsi_w'] / dv['short']['W'] + merged['rsi_m'] / dv['short']['M'])
    ) / TECHNICAL_DIVISOR['short']

    medium_raw = (
        (merged['cci_m'] / dv['medium']['M'] + merged['cci_w'] / dv['medium']['W'] + merged['cci_d'] / dv['medium']['D']) +
        (merged['macd_m'] / dv['medium']['M'] + merged['macd_w'] / dv['medium']['W'] + merged['macd_d'] / dv['medium']['D']) +
        (merged['rsi_m'] / dv['medium']['M'] + merged['rsi_w'] / dv['medium']['W'] + merged['rsi_d'] / dv['medium']['D'])
    ) / TECHNICAL_DIVISOR['medium']

    long_raw = (
        (merged['cci_m'] / dv['long']['M'] + merged['cci_w'] / dv['long']['W'] + merged['cci_d'] / dv['long']['D']) +
        (merged['macd_m'] / dv['long']['M'] + merged['macd_w'] / dv['long']['W'] + merged['macd_d'] / dv['long']['D']) +
        (merged['rsi_m'] / dv['long']['M'] + merged['rsi_w'] / dv['long']['W'] + merged['rsi_d'] / dv['long']['D'])
    ) / TECHNICAL_DIVISOR['long']

    merged['short'] = short_raw.clip(-100, 100)
    merged['medium'] = medium_raw.clip(-100, 100)
    merged['long'] = long_raw.clip(-100, 100)

    # Return as list of dicts for easy database saving
    historical_scores = []
    for _, row in merged.iterrows():
        s = row['short']
        m = row['medium']
        l = row['long']
        
        historical_scores.append({
            'date': row['date'],
            'short': None if pd.isna(s) else float(s),
            'medium': None if pd.isna(m) else float(m),
            'long': None if pd.isna(l) else float(l)
        })
        
    return historical_scores, all_indicators

def compute_overall_score(technical, safety, sentiment, timeframe):
    w = OVERALL_WEIGHTS[timeframe]
    
    if sentiment is None or str(sentiment).lower() == "not available":
        new_w_tech = w['technical'] / (w['technical'] + w['safety'])
        new_w_safety = w['safety'] / (w['technical'] + w['safety'])
        return (technical * new_w_tech) + (safety * new_w_safety)
    
    return (technical * w['technical']) + (sentiment * w['sentiment']) + (safety * w['safety'])

def compute_timeframe_sentiment(articles, timeframe_days, now):
    weighted_sum = 0.0
    total_weight = 0.0
    count = 0
    
    for art in articles:
        date_str = art.get("date", "")
        try:
            # Handle standard ISO dates from EODHD
            dt = datetime.fromisoformat(date_str)
            
            # Convert both now and dt to naive UTC datetimes for safe comparison
            if dt.tzinfo is not None:
                dt_naive = dt.astimezone(timezone.utc).replace(tzinfo=None)
            else:
                dt_naive = dt
                
            if now.tzinfo is not None:
                now_naive = now.astimezone(timezone.utc).replace(tzinfo=None)
            else:
                now_naive = now
                
            age_seconds = (now_naive - dt_naive).total_seconds()
            age_days = age_seconds / 86400.0
            
            if 0 <= age_days <= timeframe_days:
                polarity = safe_float(art.get("sentiment", {}).get("polarity", 0.0))
                # Linear decay from 1.0 (today) to 0.1 (oldest boundary)
                weight = 1.0 - 0.9 * (age_days / timeframe_days)
                weight = max(0.1, min(1.0, weight))
                
                weighted_sum += polarity * weight
                total_weight += weight
                count += 1
        except Exception:
            continue
            
    if count == 0:
        return "Not Available"
        
    raw_sentiment = weighted_sum / total_weight if total_weight > 0 else 0.0
    return raw_sentiment * 100.0

def validate_article_for_stock(article, original_symbol, company_name):
    # Fail closed, not open: with no company name to match against, there's
    # no way to tell whether an article is actually about this stock, so
    # treat it as not relevant rather than letting everything through.
    if not company_name:
        return False

    title = article.get("title", "").strip().lower()
    content = article.get("content", "").strip().lower()
    full_text = f"{title} {content}"
    
    # Layer 1: Exact Symbol Match
    article_symbols = [s.lower() for s in article.get("symbols", [])]
    if original_symbol.lower() in article_symbols:
        return True
        
    # Layer 2: Company Name Token Check
    clean_name = company_name.lower()
    for suffix in ["limited", "ltd", "incorporated", "inc", "corporation", "corp", "co"]:
        clean_name = clean_name.replace(f" {suffix}", "").strip()
        
    tokens = [t.strip() for t in clean_name.split() if len(t.strip()) >= 3]
    has_company_mention = False
    for token in tokens:
        if token in ["industries", "services", "system", "systems", "group"]:
            continue
        if token in full_text:
            has_company_mention = True
            break
            
    abbrev = original_symbol.split(".")[0].lower()
    if len(abbrev) >= 3 and abbrev in full_text:
        has_company_mention = True
        
    if not has_company_mention:
        return False
        
    # Layer 3: Conflict Exclusion Guards
    if original_symbol.upper().startswith("RELIANCE"):
        if "reliance, inc." in full_text or "reliance steel" in full_text or "steel & aluminum" in full_text:
            return False
            
    if original_symbol.upper().startswith("TCS"):
        if "container store" in full_text or "cream" in full_text or "dermatitis" in full_text or "corticosteroid" in full_text:
            return False
            
    return True

def safe_float(val, default=0.0):
    if val is None:
        return default
    try:
        if isinstance(val, str):
            val = val.strip().replace("%", "").replace(",", "")
            if val == "-" or val == "":
                return default
        return float(val)
    except ValueError:
        return default

def extract_metric(metrics_dict, group, key):
    group_list = metrics_dict.get(group, [])
    if isinstance(group_list, list):
        for item in group_list:
            if item.get("key") == key:
                return item.get("value")
    return None

def get_sorted_fiscal_keys(keys):
    filtered_keys = [k for k in keys if k and k != "TTM"]
    try:
        return sorted(filtered_keys, key=lambda x: datetime.strptime(x.strip(), "%b %Y"))
    except Exception:
        return sorted(filtered_keys)

# ---- Safety score: banding tables, split into stored vs price-driven groups ----
#
# spec/capabilities/daily-batch-data-refresh.md rules 7-8: the 11 Safety
# indicators are split into
#   * NON-PRICE components (OPM, ROCE, ROE, EPS 3Y CAGR, Revenue Growth YoY,
#     Debt to Equity, FII Activity, Market Cap) -- banded at fundamentals-refresh
#     time and persisted in stock_fundamentals.safety_components, and
#   * PRICE-DRIVEN components (RVOL, 52W High Gap, PE Ratio) -- recomputed from
#     stored candles on every daily run.
# compute_safety_scores() (full compute from raw API payloads) keeps identical
# numeric behaviour; both paths share the same banding functions and the same
# weights/proportional re-weighting in combine_safety_scores().

NON_PRICE_COMPONENT_KEYS = (
    "OPM", "ROCE", "ROE", "EPS 3Y CAGR", "Revenue Growth YoY",
    "Debt to Equity", "FII Activity", "Market Cap",
)

# Timeframe Weightings (FII is fixed at 20% in all timeframes)
SAFETY_WEIGHTS = {
    "short": {
        "FII Activity": 20, "PE Ratio": 14, "RVOL": 14, "52W High Gap": 13,
        "OPM": 9, "EPS 3Y CAGR": 9, "Revenue Growth YoY": 8, "ROCE": 5,
        "ROE": 5, "Debt to Equity": 2, "Market Cap": 1
    },
    "medium": {
        "FII Activity": 20, "EPS 3Y CAGR": 13, "Revenue Growth YoY": 11, "ROCE": 9,
        "ROE": 9, "OPM": 9, "PE Ratio": 9, "Debt to Equity": 9, "52W High Gap": 5,
        "Market Cap": 4, "RVOL": 2
    },
    "long": {
        "FII Activity": 20, "EPS 3Y CAGR": 19, "Revenue Growth YoY": 14, "ROCE": 12,
        "ROE": 12, "Debt to Equity": 11, "OPM": 8, "PE Ratio": 4, "52W High Gap": 2,
        "Market Cap": 1
    }
}

# Trading days in roughly one calendar year, for the candle-based 52W high.
CANDLES_52W = 252


def band_rvol(rvol):
    if rvol > 2.0: return 100
    elif rvol >= 1.5: return 75
    elif rvol >= 1.0: return 50
    elif rvol >= 0.5: return 0
    elif rvol >= 0.2: return -50
    return -100


def band_52w_gap(gap):
    if 0 <= gap <= 5: return 100
    elif 5 < gap <= 10: return 75
    elif 10 < gap <= 20: return 50
    elif 20 < gap <= 30: return -25
    elif 30 < gap <= 50: return -50
    elif 50 < gap <= 70: return -75
    return -100


def band_pe(pe):
    if pe < 0: return -100
    elif pe < 10: return 75
    elif pe <= 20: return 100
    elif pe <= 35: return 75
    elif pe <= 50: return 25
    elif pe <= 80: return -25
    return -75


def band_market_cap(mcap):
    if mcap > 10000: return 50
    elif mcap >= 5000: return 75
    elif mcap >= 1000: return 100
    elif mcap >= 500: return -25
    elif mcap >= 200: return -50
    elif mcap >= 100: return -75
    return -100


def compute_rvol_score(df_daily):
    """RVOL banded score: today's volume vs. the prior-20-day mean. Defaults to
    rvol=1.2 when there are fewer than 21 daily candles (unchanged behaviour)."""
    rvol = 1.2
    if df_daily is not None and len(df_daily) >= 21:
        today_vol = safe_float(df_daily['volume'].iloc[-1], 0.0)
        avg_20_vol = safe_float(df_daily['volume'].iloc[-21:-1].mean(), 1.0)
        rvol = today_vol / avg_20_vol if avg_20_vol > 0 else 1.0
    return band_rvol(rvol)


def compute_nonprice_components(ratios, stock, quarter, yoy, balance, shareholding):
    """Banded non-price Safety sub-scores plus the raw metrics persisted to
    stock_fundamentals. Returns (components, metrics); an indicator that could
    not be scored is simply absent from `components`."""
    if not ratios: ratios = {}
    if not stock: stock = {}
    if not quarter: quarter = {}
    if not yoy: yoy = {}
    if not balance: balance = {}
    if not shareholding: shareholding = {}

    reusable = stock.get("stockDetailsReusableData", {})

    scores = {}

    # Market Cap
    mcap = safe_float(reusable.get("marketCap"))
    if mcap:
        scores["Market Cap"] = band_market_cap(mcap)

    # PE (raw value only here -- banded by the price-driven group)
    # Missing is missing, never 0 (owner 2026-12-23): safe_float's 0.0 default scored an absent PE as "PE under 10" (+75), an absent
    # margin / ROCE as "under 5%" (a penalty). A PE of exactly 0 is not a real PE either.
    pe = safe_float(reusable.get("pPerEBasicExcludingExtraordinaryItemsTTM"), None)
    if pe == 0:
        pe = None

    # OPM (Operating Profit Margin)
    opm_list = quarter.get("OPM %", {})
    sorted_opm_qs = get_sorted_fiscal_keys(list(opm_list.keys()))
    latest_q = sorted_opm_qs[-1] if sorted_opm_qs else None
    opm_val = opm_list.get(latest_q) if latest_q else None
    opm = safe_float(opm_val, None)
    if opm is not None:
        if opm < 0: scores["OPM"] = -100
        elif opm > 30: scores["OPM"] = 100
        elif opm >= 20: scores["OPM"] = 75
        elif opm >= 10: scores["OPM"] = 50
        elif opm >= 5: scores["OPM"] = -25
        else: scores["OPM"] = -50

    # ROCE
    roce_list = ratios.get("ROCE %", {})
    sorted_roce_ys = get_sorted_fiscal_keys(list(roce_list.keys()))
    latest_roce_y = sorted_roce_ys[-1] if sorted_roce_ys else None
    roce_val = roce_list.get(latest_roce_y) if latest_roce_y else None
    roce = safe_float(roce_val, None)
    if roce is not None:
        if roce < 0: scores["ROCE"] = -100
        elif roce > 30: scores["ROCE"] = 100
        elif roce >= 20: scores["ROCE"] = 75
        elif roce >= 15: scores["ROCE"] = 50
        elif roce >= 10: scores["ROCE"] = -25
        elif roce >= 5: scores["ROCE"] = -50
        else: scores["ROCE"] = -75

    # ROE
    net_profit_list = yoy.get("Net Profit", {})
    equity_cap_list = balance.get("Equity Capital", {})
    reserves_list = balance.get("Reserves", {})

    sorted_np_ys = get_sorted_fiscal_keys(list(net_profit_list.keys()))
    latest_y = sorted_np_ys[-1] if sorted_np_ys else None

    roe = None
    if latest_y and latest_y in equity_cap_list and latest_y in reserves_list:
        np_val = safe_float(net_profit_list.get(latest_y), None)
        eq_val = safe_float(equity_cap_list.get(latest_y), None)
        res_val = safe_float(reserves_list.get(latest_y), None)
        if np_val is not None and eq_val is not None and res_val is not None:
            tot_equity = eq_val + res_val
            roe = (np_val / tot_equity) * 100 if tot_equity > 0 else 0.0

    if roe is not None:
        if roe < 0: scores["ROE"] = -100
        elif roe > 30: scores["ROE"] = 100
        elif roe >= 20: scores["ROE"] = 75
        elif roe >= 15: scores["ROE"] = 50
        elif roe >= 10: scores["ROE"] = -25
        elif roe >= 5: scores["ROE"] = -50
        else: scores["ROE"] = -75

    # EPS 3Y CAGR
    eps_list = yoy.get("EPS in Rs", {})
    years = get_sorted_fiscal_keys(list(eps_list.keys()))
    eps_cagr = None
    if len(years) >= 4:
        y_latest = years[-1]
        y_3yr_ago = years[-4]
        eps_latest = safe_float(eps_list.get(y_latest), None)
        eps_3yr = safe_float(eps_list.get(y_3yr_ago), None)
        if eps_latest is not None and eps_3yr is not None and eps_3yr > 0:
            ratio = eps_latest / eps_3yr
            if ratio > 0:
                eps_cagr = ((ratio) ** (1/3.0) - 1) * 100
            else:
                eps_cagr = -100.0

    if eps_cagr is not None:
        if eps_cagr < 0: scores["EPS 3Y CAGR"] = -100
        elif eps_cagr > 30: scores["EPS 3Y CAGR"] = 100
        elif eps_cagr >= 20: scores["EPS 3Y CAGR"] = 75
        elif eps_cagr >= 15: scores["EPS 3Y CAGR"] = 50
        elif eps_cagr >= 10: scores["EPS 3Y CAGR"] = -25
        elif eps_cagr >= 5: scores["EPS 3Y CAGR"] = -50
        else: scores["EPS 3Y CAGR"] = -75

    # Revenue Growth YoY
    sales_list = yoy.get("Sales", {})
    sales_years = get_sorted_fiscal_keys(list(sales_list.keys()))
    rev_score = None
    if len(sales_years) >= 3:
        y1, y2, y3 = sales_years[-3], sales_years[-2], sales_years[-1]
        s1 = safe_float(sales_list.get(y1))
        s2 = safe_float(sales_list.get(y2))
        s3 = safe_float(sales_list.get(y3))
        if s1 and s2 and s3:
            if s3 > s2 > s1:
                rev_score = 100
            elif s3 > s2 and s2 <= s1:
                rev_score = 75
            elif s3 < s2 < s1:
                rev_score = -100
            elif s3 < s2 and s2 >= s1:
                rev_score = -50
            else:
                rev_score = 25
    if rev_score is not None:
        scores["Revenue Growth YoY"] = rev_score

    # Debt to Equity (Balance sheet based)
    sorted_bs_ys = get_sorted_fiscal_keys(list(equity_cap_list.keys()))
    latest_bs_y = sorted_bs_ys[-1] if sorted_bs_ys else None
    de_ratio = None
    if latest_bs_y:
        borrowings_list = balance.get("Borrowings", {})
        bor = safe_float(borrowings_list.get(latest_bs_y), 0.0)
        eq = safe_float(equity_cap_list.get(latest_bs_y), 0.0)
        res = safe_float(reserves_list.get(latest_bs_y), 0.0)
        tot_eq = eq + res
        if tot_eq > 0:
            de_ratio = bor / tot_eq
        else:
            de_ratio = 99.0

    if de_ratio is not None:
        # Note: Banking/NBFC D/E distortion is a known limitation left unmodified per spec
        if de_ratio < 0.1: scores["Debt to Equity"] = 100
        elif de_ratio <= 0.3: scores["Debt to Equity"] = 85
        elif de_ratio <= 0.5: scores["Debt to Equity"] = 65
        elif de_ratio <= 1.0: scores["Debt to Equity"] = 25
        elif de_ratio <= 2.0: scores["Debt to Equity"] = -25
        elif de_ratio <= 3.0: scores["Debt to Equity"] = -60
        else: scores["Debt to Equity"] = -100

    # FII Activity
    fii_key = None
    for k in ["FIIs", "FPIs", "FII", "FPI"]:
        if k in shareholding:
            fii_key = k
            break

    fii_list = shareholding.get(fii_key, {}) if fii_key else {}
    fii_quarters = get_sorted_fiscal_keys(list(fii_list.keys()))
    fii_score = None
    if len(fii_quarters) >= 3:
        q1, q2, q3 = fii_quarters[-3], fii_quarters[-2], fii_quarters[-1]
        f1 = safe_float(fii_list.get(q1), None)
        f2 = safe_float(fii_list.get(q2), None)
        f3 = safe_float(fii_list.get(q3), None)
        if f1 is not None and f2 is not None and f3 is not None:
            if f3 > f2 > f1:
                fii_score = 100
            elif f3 > f2 and f2 <= f1:
                fii_score = 75
            elif f3 < f2:
                fii_score = -100
    if fii_score is not None:
        scores["FII Activity"] = fii_score

    metrics = {
        "period": latest_y or latest_q or "",
        "sales": sales_list.get(latest_y) if latest_y else None,
        "eps": eps_list.get(latest_y) if latest_y else None,
        "opm": opm,
        "roce": roce,
        "roe": roe,
        "debt_to_equity": de_ratio,
        "pe_ratio": pe,
        "market_cap": mcap,
        "fii_holding_pct": fii_list.get(fii_quarters[-1]) if fii_quarters else None
    }
    return scores, metrics


def combine_safety_scores(scores):
    """Apply the timeframe weights to whichever indicators are present, with
    proportional re-weighting over the missing ones."""
    results = {}
    for tf in ["short", "medium", "long"]:
        tf_weights = SAFETY_WEIGHTS[tf]

        weighted_sum = 0.0
        total_weight = 0.0

        for name, w in tf_weights.items():
            if name in scores:
                weighted_sum += scores[name] * w
                total_weight += w

        # Re-weight proportionally if any metrics are missing
        results[tf] = weighted_sum / total_weight if total_weight > 0 else 0.0
    return results


def compute_price_components(df_daily, pe_ratio, price_at_fetch):
    """Price-driven Safety sub-scores computed from stored daily candles (no API
    calls): RVOL, candle-based 52W High Gap, and PE rescaled to the latest close.
    52W High Gap and PE Ratio are omitted when they cannot be computed."""
    scores = {"RVOL": compute_rvol_score(df_daily)}

    if df_daily is not None and len(df_daily) > 0:
        latest_close = safe_float(df_daily['close'].iloc[-1], 0.0)
        high_52w = safe_float(df_daily['high'].iloc[-CANDLES_52W:].max(), 0.0)
        if high_52w > 0:
            gap = ((high_52w - latest_close) / high_52w) * 100
            scores["52W High Gap"] = band_52w_gap(gap)

        if pe_ratio not in (None, 0) and price_at_fetch is not None and price_at_fetch > 0 and latest_close > 0:      # stored 0 = not reported
            scores["PE Ratio"] = band_pe(pe_ratio * latest_close / price_at_fetch)
    return scores


def recombine_safety_scores(stored_components, pe_ratio, price_at_fetch, df_daily):
    """Safety recombined without any API call: stored non-price components +
    freshly computed price-driven ones, through the same weights and
    proportional re-weighting as the full compute."""
    scores = dict(stored_components or {})
    scores.update(compute_price_components(df_daily, pe_ratio, price_at_fetch))
    return {"scores": combine_safety_scores(scores), "components": scores}


def compute_safety_scores(ratios, stock, quarter, yoy, balance, shareholding, df_daily=None):
    """Full compute from raw API payloads (numerically unchanged by the
    stored/price-driven split). Uses the /stock payload's own yhigh/price/PE for
    52W gap and PE, as before."""
    if not stock: stock = {}
    reusable = stock.get("stockDetailsReusableData", {})

    scores, metrics = compute_nonprice_components(ratios, stock, quarter, yoy, balance, shareholding)

    # RVOL (Relative Volume)
    scores["RVOL"] = compute_rvol_score(df_daily)

    # 52-Week High Gap
    yhigh = safe_float(reusable.get("yhigh"))
    cmp = safe_float(reusable.get("price"))
    if yhigh and cmp:
        gap = ((yhigh - cmp) / yhigh) * 100
        scores["52W High Gap"] = band_52w_gap(gap)

    # PE Ratio
    pe = metrics["pe_ratio"]
    if pe is not None:
        scores["PE Ratio"] = band_pe(pe)

    return {
        "scores": combine_safety_scores(scores),
        "metrics": metrics
    }
