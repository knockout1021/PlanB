using System;
using cAlgo.API;
using cAlgo.API.Indicators;
using cAlgo.API.Internals;

namespace cAlgo.Robots
{
    // Trend-following breakout for BTCUSD. Small accounts. Suggested starting timeframe: M15.
    // Untested: backtest and demo trade before risking money.
    [Robot(AccessRights = AccessRights.None, AddIndicators = true)]
    public class BtcSmallAccountV3 : Robot
    {
        [Parameter("Breakout bars", DefaultValue = 40, MinValue = 5)]
        public int BreakoutBars { get; set; }

        [Parameter("Trend EMA", DefaultValue = 200, MinValue = 20)]
        public int TrendPeriod { get; set; }

        [Parameter("ATR period", DefaultValue = 14, MinValue = 2)]
        public int AtrPeriod { get; set; }

        [Parameter("Stop (ATR multiple)", DefaultValue = 1.5, MinValue = 0.5)]
        public double AtrMultiple { get; set; }

        [Parameter("Risk per trade %", DefaultValue = 0.5, MinValue = 0.1, MaxValue = 2)]
        public double RiskPercent { get; set; }

        [Parameter("Max drawdown %", DefaultValue = 30, MinValue = 1)]
        public double MaxDrawdownPercent { get; set; }

        [Parameter("Max spread (% of price)", DefaultValue = 0.1, MinValue = 0.01)]
        public double MaxSpreadPercent { get; set; }

        [Parameter("Allow shorts", DefaultValue = true)]
        public bool AllowShorts { get; set; }

        [Parameter("Min ADX", DefaultValue = 20, MinValue = 0)]
        public double MinAdx { get; set; }

        [Parameter("Exit channel bars", DefaultValue = 20, MinValue = 3)]
        public int ExitBars { get; set; }

        private DirectionalMovementSystem _dms;
        [Parameter("Max loss at min size %", DefaultValue = 10, MinValue = 1, MaxValue = 20)]
        public double MinSizeRiskCap { get; set; }

        private const string Label = "BtcSmallAccountV3";
        private ExponentialMovingAverage _ema;
        private AverageTrueRange _atr;
        private double _peakEquity;
        private bool _halted;

        protected override void OnStart()
        {
            _ema = Indicators.ExponentialMovingAverage(Bars.ClosePrices, TrendPeriod);
            _atr = Indicators.AverageTrueRange(AtrPeriod, MovingAverageType.Exponential);
            _dms = Indicators.DirectionalMovementSystem(14);
            _peakEquity = Account.Equity;
        }

        protected override void OnTick()
        {
            _peakEquity = Math.Max(_peakEquity, Account.Equity);
            if (!_halted && Account.Equity <= _peakEquity * (1 - MaxDrawdownPercent / 100))
            {
                _halted = true;
                Print("Max drawdown reached. Closing and halting.");
            }

            if (_halted)
                foreach (var p in Positions.FindAll(Label, SymbolName))
                    ClosePosition(p);
        }

        protected override void OnBar()
        {
            if (_halted || Bars.Count < Math.Max(TrendPeriod, Math.Max(BreakoutBars, ExitBars)) + 12)
                return;

            double close = Bars.ClosePrices.Last(1);
            double atr = _atr.Result.Last(1);
            var open = Positions.FindAll(Label, SymbolName);

            if (open.Length > 0)
            {
                double exitHigh = double.MinValue;
                double exitLow = double.MaxValue;
                for (int i = 2; i <= ExitBars + 1; i++)
                {
                    exitHigh = Math.Max(exitHigh, Bars.HighPrices.Last(i));
                    exitLow = Math.Min(exitLow, Bars.LowPrices.Last(i));
                }

                foreach (var p in open)
                {
                    bool exit = p.TradeType == TradeType.Buy ? close < exitLow : close > exitHigh;
                    if (exit)
                        ClosePosition(p);
                    else
                        Trail(p, close, atr);
                }
                return;
            }

            if (Symbol.Spread > close * MaxSpreadPercent / 100)
                return;

            double high = double.MinValue;
            double low = double.MaxValue;
            for (int i = 2; i <= BreakoutBars + 1; i++)
            {
                high = Math.Max(high, Bars.HighPrices.Last(i));
                low = Math.Min(low, Bars.LowPrices.Last(i));
            }

            double ema = _ema.Result.Last(1);
            double pastEma = _ema.Result.Last(11);
            if (_dms.ADX.Last(1) < MinAdx)
                return;

            if (close > high && close > ema && ema > pastEma)
                Enter(TradeType.Buy, atr);
            else if (AllowShorts && close < low && close < ema && ema < pastEma)
                Enter(TradeType.Sell, atr);
        }

        private void Enter(TradeType type, double atr)
        {
            double stopPips = atr * AtrMultiple / Symbol.PipSize;
            double riskMoney = Account.Equity * RiskPercent / 100;
            double volume = Symbol.VolumeForFixedRisk(riskMoney, stopPips, RoundingMode.Down);

            if (volume < Symbol.VolumeInUnitsMin)
            {
                volume = Symbol.VolumeInUnitsMin;
                double loss = volume * stopPips * Symbol.PipValue;
                if (loss > Account.Equity * MinSizeRiskCap / 100)
                {
                    Print("Skipped: minimum size would risk {0:F2}", loss);
                    return;
                }
            }

            volume = Math.Min(volume, Symbol.VolumeInUnitsMax);
            var result = ExecuteMarketOrder(type, SymbolName, volume, Label, stopPips, null);
            if (!result.IsSuccessful)
                Print("Order failed: {0}", result.Error);
        }

        private void Trail(Position p, double close, double atr)
        {
            bool isLong = p.TradeType == TradeType.Buy;
            double stop = Math.Round(
                isLong ? close - atr * AtrMultiple : close + atr * AtrMultiple,
                Symbol.Digits);

            bool better = p.StopLoss == null ||
                          (isLong ? stop > p.StopLoss.Value : stop < p.StopLoss.Value);
            bool valid = isLong ? stop < Symbol.Bid : stop > Symbol.Ask;

            if (better && valid)
                p.ModifyStopLossPrice(stop);
        }
    }
}
