// Trial3 enhanced EMA pullback cBot.
// Baseline: EMA 9/21 pullback reclaim, M15 EMA 20/50 trend, RSI and ADX confirmation.
// Enhancements: spread-to-volatility entry filter, daily equity-loss lock, and equity-based sizing.
// Keep the entry model intact to preserve its trading opportunities; validate with realistic costs.
using System;
using System.Collections.Generic;
using cAlgo.API;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(AccessRights = AccessRights.None, TimeZone = TimeZones.UTC)]
    public class Trial3 : Robot
    {
        [Parameter("Entry fast EMA", DefaultValue = 9, MinValue = 2)] public int EntryFast { get; set; }
        [Parameter("Entry slow EMA", DefaultValue = 21, MinValue = 3)] public int EntrySlow { get; set; }
        [Parameter("Trend fast EMA", DefaultValue = 20, MinValue = 2)] public int TrendFast { get; set; }
        [Parameter("Trend slow EMA", DefaultValue = 50, MinValue = 3)] public int TrendSlow { get; set; }
        [Parameter("RSI period", DefaultValue = 14, MinValue = 2)] public int RsiPeriod { get; set; }
        [Parameter("Minimum buy RSI", DefaultValue = 52.0, MinValue = 40, MaxValue = 60)] public double BuyRsiMin { get; set; }
        [Parameter("Maximum buy RSI", DefaultValue = 68.0, MinValue = 55, MaxValue = 85)] public double BuyRsiMax { get; set; }
        [Parameter("Minimum sell RSI", DefaultValue = 32.0, MinValue = 15, MaxValue = 45)] public double SellRsiMin { get; set; }
        [Parameter("Maximum sell RSI", DefaultValue = 48.0, MinValue = 40, MaxValue = 60)] public double SellRsiMax { get; set; }
        [Parameter("ADX period", DefaultValue = 14, MinValue = 2)] public int AdxPeriod { get; set; }
        [Parameter("Minimum ADX", DefaultValue = 18.0, MinValue = 5)] public double MinAdx { get; set; }
        [Parameter("ATR period", DefaultValue = 14, MinValue = 2)] public int AtrPeriod { get; set; }
        [Parameter("ATR stop multiplier", DefaultValue = 1.5, MinValue = 0.2)] public double AtrStop { get; set; }
        [Parameter("Reward to risk", DefaultValue = 1.35, MinValue = 0.2)] public double Reward { get; set; }
        [Parameter("Break-even trigger R", DefaultValue = 0.75, MinValue = 0.2)] public double BreakEvenTriggerR { get; set; }
        [Parameter("Break-even offset R", DefaultValue = 0.05, MinValue = 0)] public double BreakEvenOffsetR { get; set; }
        [Parameter("Trailing start R", DefaultValue = 1.05, MinValue = 0.5)] public double TrailStartR { get; set; }
        [Parameter("Trailing ATR multiplier", DefaultValue = 1.0, MinValue = 0.2)] public double TrailAtrMultiplier { get; set; }
        [Parameter("Maximum entry distance ATR", DefaultValue = 1.0, MinValue = 0.2)] public double MaxEntryDistanceAtr { get; set; }
        [Parameter("Minimum DI separation", DefaultValue = 3.0, MinValue = 0)] public double MinDiSeparation { get; set; }
        [Parameter("Minimum candle body ATR", DefaultValue = 0.12, MinValue = 0)] public double MinBodyAtr { get; set; }
        [Parameter("Maximum candle range ATR", DefaultValue = 2.2, MinValue = 0.2)] public double MaxRangeAtr { get; set; }
        [Parameter("Risk percent", DefaultValue = 0.25, MinValue = 0.01, MaxValue = 1)] public double RiskPercent { get; set; }
        [Parameter("Maximum spread / ATR", DefaultValue = 0.15, MinValue = 0.01, MaxValue = 1)] public double MaxSpreadAtr { get; set; }
        [Parameter("Daily equity loss limit %", DefaultValue = 3.0, MinValue = 0.5, MaxValue = 20)] public double DailyLossLimitPercent { get; set; }
        [Parameter("Allow live account", DefaultValue = false)] public bool AllowLive { get; set; }

        private const string Label = "trial3";
        private Bars m5, m15;
        private DateTime lastBar;
        private DateTime tradingDay;
        private double dayStartEquity;
        private bool dailyLocked;
        private readonly Dictionary<long, double> initialRiskPips = new Dictionary<long, double>();

        protected override void OnStart()
        {
            if (Account.IsLive && !AllowLive)
            {
                Print("Stopped: live trading is disabled.");
                Stop();
                return;
            }

            m5 = MarketData.GetBars(TimeFrame.Minute5);
            m15 = MarketData.GetBars(TimeFrame.Minute15);
            while (m5.Count < Math.Max(EntrySlow, AtrPeriod) + 20 && m5.LoadMoreHistory() > 0) { }
            while (m15.Count < TrendSlow + 20 && m15.LoadMoreHistory() > 0) { }
            lastBar = m5.OpenTimes.LastValue;
            tradingDay = Server.Time.Date;
            dayStartEquity = Account.Equity;
            Print("Trial3 enhanced EMA pullback started on {0}; M5={1}, M15={2}", SymbolName, m5.Count, m15.Count);
        }

        protected override void OnTick()
        {
            UpdateDailyGuard();
            ManageOpenPositions();
            if (dailyLocked || m5 == null || m15 == null || m5.OpenTimes.LastValue == lastBar) return;
            lastBar = m5.OpenTimes.LastValue;

            int closed = m5.Count - 2;
            int trendClosed = m15.Count - 2;
            if (closed < Math.Max(EntrySlow, AtrPeriod) + 5 || trendClosed < TrendSlow + 5) return;
            if (Positions.Find(Label, SymbolName) != null) return;

            double[] closes = Closes(m5, closed + 1);
            double[] fast = Ema(closes, EntryFast);
            double[] slow = Ema(closes, EntrySlow);
            double[] trendCloses = Closes(m15, trendClosed + 1);
            double[] trendFast = Ema(trendCloses, TrendFast);
            double[] trendSlow = Ema(trendCloses, TrendSlow);

            int prev = closed - 1;
            double rsiNow = Rsi(closes, RsiPeriod);
            double atr = 0;
            for (int k = closed - AtrPeriod + 1; k <= closed; k++) atr += TrueRange(k);
            atr /= AtrPeriod;
            if (atr <= 0) return;

            // Avoid entries when transaction spread is large relative to current volatility.
            if (Symbol.Spread > atr * MaxSpreadAtr) return;

            double adx, plus, minus;
            Adx(closed + 1, AdxPeriod, out adx, out plus, out minus);

            double candleRange = m5.HighPrices[closed] - m5.LowPrices[closed];
            double candleBody = Math.Abs(m5.ClosePrices[closed] - m5.OpenPrices[closed]);
            if (candleRange <= 0 || candleRange > atr * MaxRangeAtr || candleBody < atr * MinBodyAtr) return;

            // Reject weak reclaim candles that close far from the direction of the move.
            double closeLocation = (m5.ClosePrices[closed] - m5.LowPrices[closed]) / candleRange;
            bool strongBullClose = closeLocation >= 0.65;
            bool strongBearClose = closeLocation <= 0.35;

            // Require both M15 trend EMAs to be moving in the trade direction.
            bool bullishTrend = trendCloses[trendClosed] > trendFast[trendClosed]
                && trendFast[trendClosed] > trendSlow[trendClosed]
                && trendFast[trendClosed] > trendFast[trendClosed - 1]
                && trendSlow[trendClosed] >= trendSlow[trendClosed - 1]
                && fast[closed] > slow[closed]
                && fast[closed] > fast[prev];
            bool bearishTrend = trendCloses[trendClosed] < trendFast[trendClosed]
                && trendFast[trendClosed] < trendSlow[trendClosed]
                && trendFast[trendClosed] < trendFast[trendClosed - 1]
                && trendSlow[trendClosed] <= trendSlow[trendClosed - 1]
                && fast[closed] < slow[closed]
                && fast[closed] < fast[prev];

            bool buyReclaim = m5.ClosePrices[prev] <= fast[prev]
                && m5.ClosePrices[closed] > fast[closed]
                && m5.ClosePrices[closed] > m5.OpenPrices[closed]
                && strongBullClose && rsiNow >= BuyRsiMin && rsiNow <= BuyRsiMax
                && (m5.ClosePrices[closed] - fast[closed]) <= atr * MaxEntryDistanceAtr;
            bool sellReclaim = m5.ClosePrices[prev] >= fast[prev]
                && m5.ClosePrices[closed] < fast[closed]
                && m5.ClosePrices[closed] < m5.OpenPrices[closed]
                && strongBearClose && rsiNow >= SellRsiMin && rsiNow <= SellRsiMax
                && (fast[closed] - m5.ClosePrices[closed]) <= atr * MaxEntryDistanceAtr;

            if (adx >= MinAdx && plus - minus >= MinDiSeparation && bullishTrend && buyReclaim)
                Open(TradeType.Buy, atr);
            else if (adx >= MinAdx && minus - plus >= MinDiSeparation && bearishTrend && sellReclaim)
                Open(TradeType.Sell, atr);
        }

        private void ManageOpenPositions()
        {
            foreach (var position in Positions.FindAll(Label, SymbolName))
            {
                double initialRisk;
                if (!initialRiskPips.TryGetValue(position.Id, out initialRisk) || initialRisk <= 0)
                    continue;

                double favorablePips = position.Pips;
                if (favorablePips < initialRisk * BreakEvenTriggerR)
                    continue;

                double offset = initialRisk * BreakEvenOffsetR * Symbol.PipSize;
                double candidate;
                if (position.TradeType == TradeType.Buy)
                {
                    candidate = position.EntryPrice + offset;
                    if (favorablePips >= initialRisk * TrailStartR)
                        candidate = Math.Max(candidate, Symbol.Bid - CurrentAtr() * TrailAtrMultiplier);
                    if (candidate >= Symbol.Bid) continue;
                    if (!position.StopLoss.HasValue || candidate > position.StopLoss.Value + Symbol.TickSize)
                        position.ModifyStopLossPrice(Math.Round(candidate / Symbol.TickSize) * Symbol.TickSize);
                }
                else
                {
                    candidate = position.EntryPrice - offset;
                    if (favorablePips >= initialRisk * TrailStartR)
                        candidate = Math.Min(candidate, Symbol.Ask + CurrentAtr() * TrailAtrMultiplier);
                    if (candidate <= Symbol.Ask) continue;
                    if (!position.StopLoss.HasValue || candidate < position.StopLoss.Value - Symbol.TickSize)
                        position.ModifyStopLossPrice(Math.Round(candidate / Symbol.TickSize) * Symbol.TickSize);
                }
            }
        }

        private double CurrentAtr()
        {
            int closed = m5.Count - 2;
            if (closed < AtrPeriod + 1) return 0;
            double atr = 0;
            for (int k = closed - AtrPeriod + 1; k <= closed; k++) atr += TrueRange(k);
            return atr / AtrPeriod;
        }

        private void UpdateDailyGuard()
        {
            if (Server.Time.Date != tradingDay)
            {
                tradingDay = Server.Time.Date;
                dayStartEquity = Account.Equity;
                dailyLocked = false;
                Print("Daily equity guard reset. Starting equity: {0:F2}", dayStartEquity);
            }

            if (!dailyLocked && dayStartEquity > 0 &&
                Account.Equity <= dayStartEquity * (1.0 - DailyLossLimitPercent / 100.0))
            {
                dailyLocked = true;
                Print("Daily equity loss limit reached ({0:F2}%). New entries disabled until the next UTC day.",
                    DailyLossLimitPercent);
            }
        }

        private void Open(TradeType type, double atr)
        {
            double distance = Math.Round(atr * AtrStop / Symbol.TickSize) * Symbol.TickSize;
            double stopPips = distance / Symbol.PipSize;
            double targetPips = stopPips * Reward;
            double riskMoney = Account.Equity * RiskPercent / 100.0;
            double lossPerUnit = stopPips * Symbol.PipValue;
            if (riskMoney <= 0 || lossPerUnit <= 0) return;

            double raw = riskMoney / lossPerUnit;
            double volume = Symbol.NormalizeVolumeInUnits(Math.Min(raw, Symbol.VolumeInUnitsMax), RoundingMode.Down);
            if (raw < Symbol.VolumeInUnitsMin || volume < Symbol.VolumeInUnitsMin) return;

            var result = ExecuteMarketOrder(type, SymbolName, volume, Label, stopPips, targetPips);
            if (result.IsSuccessful)
            {
                initialRiskPips[result.Position.Id] = stopPips;
                Print("{0} opened; volume={1}; SL={2:F2} pips; TP={3:F2} pips; planned risk={4:F2}",
                    type, volume, stopPips, targetPips, riskMoney);
            }
            else
            {
                Print("Order rejected: {0}", result.Error);
            }
        }

        private static double[] Closes(Bars bars, int count)
        {
            var values = new double[count];
            for (int k = 0; k < count; k++) values[k] = bars.ClosePrices[k];
            return values;
        }

        private static double[] Ema(double[] values, int period)
        {
            var result = new double[values.Length];
            double alpha = 2.0 / (period + 1.0);
            result[0] = values[0];
            for (int k = 1; k < values.Length; k++)
                result[k] = result[k - 1] + alpha * (values[k] - result[k - 1]);
            return result;
        }

        private static double Rsi(double[] closes, int period)
        {
            if (closes.Length <= period) return 50;
            double gain = 0, loss = 0;
            for (int k = 1; k <= period; k++)
            {
                double change = closes[k] - closes[k - 1];
                gain += Math.Max(change, 0);
                loss += Math.Max(-change, 0);
            }
            gain /= period;
            loss /= period;
            for (int k = period + 1; k < closes.Length; k++)
            {
                double change = closes[k] - closes[k - 1];
                gain = (gain * (period - 1) + Math.Max(change, 0)) / period;
                loss = (loss * (period - 1) + Math.Max(-change, 0)) / period;
            }
            if (loss == 0) return gain == 0 ? 50 : 100;
            return 100 - 100 / (1 + gain / loss);
        }

        private double TrueRange(int index)
        {
            double previous = m5.ClosePrices[index - 1];
            return Math.Max(m5.HighPrices[index], previous) - Math.Min(m5.LowPrices[index], previous);
        }

        private void Adx(int count, int period, out double adx, out double plus, out double minus)
        {
            var p = new double[count];
            var m = new double[count];
            for (int k = 1; k < count; k++)
            {
                double up = Math.Max(m5.HighPrices[k] - m5.HighPrices[k - 1], 0);
                double down = Math.Max(m5.LowPrices[k - 1] - m5.LowPrices[k], 0);
                if (up > down) down = 0;
                else if (down > up) up = 0;
                else { up = 0; down = 0; }
                double tr = TrueRange(k);
                p[k] = tr > 0 ? 100 * up / tr : 0;
                m[k] = tr > 0 ? 100 * down / tr : 0;
            }
            double[] pd = Ema(p, period), md = Ema(m, period);
            var dx = new double[count];
            for (int k = 0; k < count; k++)
                dx[k] = pd[k] + md[k] > 0 ? 100 * Math.Abs(pd[k] - md[k]) / (pd[k] + md[k]) : 0;
            adx = Ema(dx, period)[count - 1];
            plus = pd[count - 1];
            minus = md[count - 1];
        }
    }
}