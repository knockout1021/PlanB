using System;
using cAlgo.API;
using cAlgo.API.Indicators;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    [Robot(TimeZone = TimeZones.UTC, AccessRights = AccessRights.None)]
    public class Trial3 : Robot
    {
        [Parameter("Risk (%)", DefaultValue = 0.5, MinValue = 0.1, MaxValue = 5.0)]
        public double RiskPercent { get; set; }

        [Parameter("Fast EMA", DefaultValue = 8, MinValue = 2)]
        public int FastEmaPeriod { get; set; }

        [Parameter("Slow EMA", DefaultValue = 21, MinValue = 3)]
        public int SlowEmaPeriod { get; set; }

        [Parameter("Trend EMA Fast (M15)", DefaultValue = 50, MinValue = 2)]
        public int TrendFastPeriod { get; set; }

        [Parameter("Trend EMA Slow (M15)", DefaultValue = 200, MinValue = 3)]
        public int TrendSlowPeriod { get; set; }

        [Parameter("RSI Period", DefaultValue = 14, MinValue = 2)]
        public int RsiPeriod { get; set; }

        [Parameter("ADX Period", DefaultValue = 14, MinValue = 2)]
        public int AdxPeriod { get; set; }

        [Parameter("Minimum ADX", DefaultValue = 18, MinValue = 1)]
        public double MinimumAdx { get; set; }

        [Parameter("ATR Period", DefaultValue = 14, MinValue = 2)]
        public int AtrPeriod { get; set; }

        [Parameter("ATR Stop Multiplier", DefaultValue = 2.5, MinValue = 0.5)]
        public double AtrStopMultiplier { get; set; }

        [Parameter("Reward/Risk", DefaultValue = 2.0, MinValue = 1.0)]
        public double RewardRisk { get; set; }

        private const string BotLabel = "Trial3-20261224";
        private ExponentialMovingAverage _fastEma;
        private ExponentialMovingAverage _slowEma;
        private RelativeStrengthIndex _rsi;
        private DirectionalMovementSystem _dms;
        private AverageTrueRange _atr;
        private Bars _trendBars;
        private ExponentialMovingAverage _trendFast;
        private ExponentialMovingAverage _trendSlow;

        protected override void OnStart()
        {
            if (TimeFrame != TimeFrame.Minute5)
                Print("NOTICE: Trial3 was designed for M5. Current chart timeframe: {0}", TimeFrame);

            _fastEma = Indicators.ExponentialMovingAverage(Bars.ClosePrices, FastEmaPeriod);
            _slowEma = Indicators.ExponentialMovingAverage(Bars.ClosePrices, SlowEmaPeriod);
            _rsi = Indicators.RelativeStrengthIndex(Bars.ClosePrices, RsiPeriod);
            _dms = Indicators.DirectionalMovementSystem(AdxPeriod);
            _atr = Indicators.AverageTrueRange(AtrPeriod, MovingAverageType.Exponential);

            _trendBars = MarketData.GetBars(TimeFrame.Minute15);
            _trendFast = Indicators.ExponentialMovingAverage(_trendBars.ClosePrices, TrendFastPeriod);
            _trendSlow = Indicators.ExponentialMovingAverage(_trendBars.ClosePrices, TrendSlowPeriod);

            Print("Trial3 started on {0} {1}. Balance before any trade: {2}", SymbolName, TimeFrame, Account.Balance);
        }

        protected override void OnBarClosed()
        {
            int requiredM5 = Math.Max(SlowEmaPeriod, Math.Max(RsiPeriod, Math.Max(AdxPeriod, AtrPeriod))) + 3;
            if (Bars.Count < requiredM5 || _trendBars.Count < TrendSlowPeriod + 3)
                return;

            if (Positions.Find(BotLabel, SymbolName) != null)
                return;

            double fastNow = _fastEma.Result.Last(0);
            double fastPrev = _fastEma.Result.Last(1);
            double slowNow = _slowEma.Result.Last(0);
            double slowPrev = _slowEma.Result.Last(1);
            double rsi = _rsi.Result.Last(0);
            double adx = _dms.ADX.Last(0);
            double plusDi = _dms.DIPlus.Last(0);
            double minusDi = _dms.DIMinus.Last(0);
            double atr = _atr.Result.Last(0);

            double trendFast = _trendFast.Result.Last(0);
            double trendSlow = _trendSlow.Result.Last(0);

            if (atr <= 0 || Symbol.PipSize <= 0)
                return;

            bool bullishCross = fastPrev <= slowPrev && fastNow > slowNow;
            bool bearishCross = fastPrev >= slowPrev && fastNow < slowNow;
            bool bullishTrend = trendFast > trendSlow;
            bool bearishTrend = trendFast < trendSlow;

            bool buySignal = bullishCross && bullishTrend && rsi > 50 && rsi < 70 &&
                             adx >= MinimumAdx && plusDi > minusDi;
            bool sellSignal = bearishCross && bearishTrend && rsi < 50 && rsi > 30 &&
                              adx >= MinimumAdx && minusDi > plusDi;

            if (!buySignal && !sellSignal)
                return;

            double stopLossPips = (atr * AtrStopMultiplier) / Symbol.PipSize;
            if (stopLossPips <= 0 || double.IsNaN(stopLossPips) || double.IsInfinity(stopLossPips))
                return;

            double riskAmount = Account.Balance * (RiskPercent / 100.0);
            double volume = Symbol.VolumeForFixedRisk(riskAmount, stopLossPips, RoundingMode.Down);
            volume = Symbol.NormalizeVolumeInUnits(volume, RoundingMode.Down);

            if (volume < Symbol.VolumeInUnitsMin)
            {
                Print("Signal skipped: calculated volume {0} is below minimum {1}. Balance: {2}",
                    volume, Symbol.VolumeInUnitsMin, Account.Balance);
                return;
            }

            double takeProfitPips = stopLossPips * RewardRisk;
            TradeType direction = buySignal ? TradeType.Buy : TradeType.Sell;
            double balanceBefore = Account.Balance;

            Print("{0} signal. Balance before trade: {1}; volume: {2}; SL: {3} pips; TP: {4} pips",
                direction, balanceBefore, volume, stopLossPips, takeProfitPips);

            TradeResult result = ExecuteMarketOrder(direction, SymbolName, volume, BotLabel,
                stopLossPips, takeProfitPips);

            if (result.IsSuccessful)
            {
                Print("Order accepted. Position ID: {0}. Balance after execution: {1}",
                    result.Position.Id, Account.Balance);
            }
            else
            {
                Print("Order failed: {0}. Balance after attempt: {1}", result.Error, Account.Balance);
            }
        }

        protected override void OnStop()
        {
            Print("Trial3 stopped. Final account balance: {0}", Account.Balance);
        }
    }
}
