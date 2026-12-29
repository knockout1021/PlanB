// cTrader port of trial3.mq5 (v1.10). Indicators are calculated the way MetaTrader 5 does them.
using System;
using cAlgo.API;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(AccessRights = AccessRights.None, TimeZone = TimeZones.UTC)]
    public class Trial3 : Robot
    {
        [Parameter("Entry fast EMA", DefaultValue = 8, MinValue = 1)] public int EntryFast { get; set; }
        [Parameter("Entry slow EMA", DefaultValue = 21, MinValue = 2)] public int EntrySlow { get; set; }
        [Parameter("Trend fast EMA", DefaultValue = 50, MinValue = 1)] public int TrendFast { get; set; }
        [Parameter("Trend slow EMA", DefaultValue = 200, MinValue = 2)] public int TrendSlow { get; set; }
        [Parameter("RSI period", DefaultValue = 14, MinValue = 2)] public int RsiPeriod { get; set; }
        [Parameter("Buy RSI minimum", DefaultValue = 55.0)] public double BuyRsi { get; set; }
        [Parameter("Sell RSI maximum", DefaultValue = 45.0)] public double SellRsi { get; set; }
        [Parameter("ADX period", DefaultValue = 14, MinValue = 2)] public int AdxPeriod { get; set; }
        [Parameter("Minimum ADX", DefaultValue = 20.0)] public double MinAdx { get; set; }
        [Parameter("ATR period", DefaultValue = 14, MinValue = 1)] public int AtrPeriod { get; set; }
        [Parameter("ATR stop multiplier", DefaultValue = 2.5)] public double AtrStop { get; set; }
        [Parameter("Reward to risk", DefaultValue = 2.0)] public double Reward { get; set; }
        [Parameter("Risk percent", DefaultValue = 0.5, MinValue = 0.01, MaxValue = 100)] public double RiskPercent { get; set; }
        [Parameter("Allow live account", DefaultValue = false)] public bool AllowLive { get; set; }

        private const string Label = "trial3";
        private Bars m5, m15;
        private DateTime lastBar;

        protected override void OnStart()
        {
            if (Account.IsLive && !AllowLive)
            {
                Print("Stopped: this is a LIVE account. Turn on 'Allow live account' only if you mean it.");
                Stop();
                return;
            }
            m5 = MarketData.GetBars(TimeFrame.Minute5);
            m15 = MarketData.GetBars(TimeFrame.Minute15);
            while (m5.Count < 1000 && m5.LoadMoreHistory() > 0) { }
            while (m15.Count < 1000 && m15.LoadMoreHistory() > 0) { }
            lastBar = m5.OpenTimes.LastValue;
            Print("trial3 started on {0}. M5 bars={1}, M15 bars={2}", SymbolName, m5.Count, m15.Count);
        }

        protected override void OnTick()
        {
            if (m5 == null || m5.OpenTimes.LastValue == lastBar) return;
            lastBar = m5.OpenTimes.LastValue;
            if (m5.Count < TrendSlow + 5 || m15.Count < TrendSlow + 5) return;
            if (Positions.Find(Label, SymbolName) != null) return;

            int n = m5.Count - 1;
            int i = n - 1;

            double[] fast = Ema(Closes(m5, n), EntryFast), slow = Ema(Closes(m5, n), EntrySlow);
            double[] trend = Closes(m15, m15.Count - 1);
            double[] trendFast = Ema(trend, TrendFast), trendSlow = Ema(trend, TrendSlow);
            double tf = trendFast[trend.Length - 1], ts = trendSlow[trend.Length - 1];

            double rsi = Rsi(Closes(m5, n), RsiPeriod);
            double adx, plus, minus;
            Adx(n, AdxPeriod, out adx, out plus, out minus);
            double atr = 0;
            for (int k = n - AtrPeriod; k < n; k++) atr += TrueRange(k);
            atr /= AtrPeriod;
            if (atr <= 0) return;

            bool crossUp = fast[i] > slow[i] && fast[i - 1] <= slow[i - 1];
            bool crossDown = fast[i] < slow[i] && fast[i - 1] >= slow[i - 1];

            if (crossUp && tf > ts && adx >= MinAdx && plus > minus && rsi >= BuyRsi)
                Open(TradeType.Buy, atr);
            else if (crossDown && tf < ts && adx >= MinAdx && minus > plus && rsi <= SellRsi)
                Open(TradeType.Sell, atr);
        }

        private void Open(TradeType type, double atr)
        {
            double distance = Math.Round(atr * AtrStop / Symbol.TickSize) * Symbol.TickSize;
            double stopPips = distance / Symbol.PipSize;
            double targetPips = stopPips * Reward;

            double riskMoney = Account.Balance * RiskPercent / 100.0;
            double lossPerUnit = stopPips * Symbol.PipValue;
            if (riskMoney <= 0 || lossPerUnit <= 0) return;

            double raw = riskMoney / lossPerUnit;
            double volume = Symbol.NormalizeVolumeInUnits(Math.Min(raw, Symbol.VolumeInUnitsMax), RoundingMode.Down);
            if (raw < Symbol.VolumeInUnitsMin || volume < Symbol.VolumeInUnitsMin)
            {
                Print("Setup skipped: risk-sized volume {0} is below the minimum {1}", raw, Symbol.VolumeInUnitsMin);
                return;
            }

            var result = ExecuteMarketOrder(type, SymbolName, volume, Label, stopPips, targetPips);
            if (result.IsSuccessful)
                Print("{0} opened. Volume={1} stop={2} pips target={3} pips risk={4:F2}", type, volume, stopPips, targetPips, riskMoney);
            else
                Print("Order rejected: {0}", result.Error);
        }

        private static double[] Closes(Bars bars, int count)
        {
            var values = new double[count];
            for (int k = 0; k < count; k++) values[k] = bars.ClosePrices[k];
            return values;
        }

        private static double[] Ema(double[] v, int period)
        {
            var e = new double[v.Length];
            double a = 2.0 / (period + 1);
            e[0] = v[0];
            for (int k = 1; k < v.Length; k++) e[k] = e[k - 1] + a * (v[k] - e[k - 1]);
            return e;
        }

        private static double Rsi(double[] c, int period)
        {
            double up = 0, down = 0;
            for (int k = 1; k < c.Length; k++)
            {
                double d = c[k] - c[k - 1], gain = Math.Max(d, 0), loss = Math.Max(-d, 0);
                if (k <= period) { up += gain / period; down += loss / period; }
                else { up = (up * (period - 1) + gain) / period; down = (down * (period - 1) + loss) / period; }
            }
            if (down == 0) return up == 0 ? 50 : 100;
            return 100 - 100 / (1 + up / down);
        }

        private double TrueRange(int k)
        {
            double previous = m5.ClosePrices[k - 1];
            return Math.Max(m5.HighPrices[k], previous) - Math.Min(m5.LowPrices[k], previous);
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