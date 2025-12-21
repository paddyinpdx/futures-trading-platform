"""
Zero DTE Option Price Simulator

Simplified model capturing key 0DTE dynamics:
- Time decay (theta) accelerates toward expiry
- Delta varies with moneyness
- Extrinsic value collapses as expiry approaches

Not Black-Scholes accurate, but captures the essential behavior
for strategy validation purposes.
"""

import math
from datetime import datetime, time
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from logger import log_info, log_debug, log_error, log_warning

@dataclass
class OptionQuote:
    """Simulated option quote."""
    option_type: str  # 'call' or 'put'
    strike: Decimal
    underlying_price: Decimal
    price: Decimal
    intrinsic: Decimal
    extrinsic: Decimal
    delta: Decimal
    minutes_to_expiry: int
    gamma: Decimal = Decimal("0")  # Simulated gamma
    iv: Decimal = Decimal("0")     # Simulated IV


class ZeroDTESimulator:
    """
    Simplified 0DTE option pricing model.
    
    Captures key dynamics:
    - Time decay accelerates toward expiry (sqrt decay)
    - Delta varies with moneyness (sigmoid approximation)
    - Extrinsic value peaks ATM and decreases ITM/OTM
    """
    
    # SPX 0DTE typically expires at 4:00 PM ET / 1:00 PM PT
    MARKET_OPEN = time(6, 30)   # 6:30 AM PT
    MARKET_CLOSE = time(13, 0)  # 1:00 PM PT (SPX 0DTE expiry)
    TOTAL_MINUTES = 390  # 6.5 hours
    
    def __init__(
        self, 
        base_extrinsic: float = 4.00,
        strike_interval: int = 5,
        market_open: time = None,
        market_close: time = None
    ):
        """
        Initialize simulator.
        
        Args:
            base_extrinsic: Base ATM extrinsic value at market open.
                           Roughly VIX / 5 (VIX 20 ≈ $4.00)
            strike_interval: SPX strike interval (typically 5)
            market_open: Override market open time
            market_close: Override market close/expiry time
        """
        self.base_extrinsic = Decimal(str(base_extrinsic))
        self.strike_interval = strike_interval
        self.market_open = market_open or self.MARKET_OPEN
        self.market_close = market_close or self.MARKET_CLOSE
        
        # Calculate total trading minutes
        open_mins = self.market_open.hour * 60 + self.market_open.minute
        close_mins = self.market_close.hour * 60 + self.market_close.minute
        self.total_minutes = close_mins - open_mins
    
    def round_to_strike(self, price: Decimal) -> Decimal:
        """Round price to nearest strike."""
        interval = Decimal(str(self.strike_interval))
        return (price / interval).quantize(Decimal('1'), rounding=ROUND_HALF_UP) * interval
    
    def minutes_to_expiry(self, current_time: time) -> int:
        """Calculate minutes remaining until expiry."""
        current_minutes = current_time.hour * 60 + current_time.minute
        close_minutes = self.market_close.hour * 60 + self.market_close.minute
        return max(0, close_minutes - current_minutes)
    
    def time_decay_factor(self, minutes_remaining: int) -> Decimal:
        """
        Time value decays with square root of time.
        
        Examples:
        - At open (390 min): factor = 1.0
        - At midday (195 min): factor ≈ 0.71
        - At 30 min left: factor ≈ 0.28
        - At 5 min left: factor ≈ 0.11
        """
        if minutes_remaining <= 0:
            return Decimal("0")
        ratio = minutes_remaining / self.total_minutes
        return Decimal(str(round(math.sqrt(ratio), 4)))
    
    def calc_delta(
        self, 
        underlying: Decimal, 
        strike: Decimal, 
        option_type: str,
        minutes_remaining: int = None
    ) -> Decimal:
        """
        Calculate delta based on moneyness.
        
        Uses sigmoid approximation:
        - ATM ≈ 0.50
        - Deep ITM → 1.0
        - Deep OTM → 0.0
        
        Delta also increases slightly as expiry approaches (gamma effect).
        """
        distance = float(underlying - strike)
        
        # Normalize by a "width" factor
        # Tighter as expiry approaches (gamma effect)
        if minutes_remaining and minutes_remaining < 60:
            width = 10.0  # Much more sensitive near expiry
        elif minutes_remaining and minutes_remaining < 120:
            width = 15.0
        else:
            width = 20.0
        
        # Sigmoid: 1 / (1 + e^(-x))
        x = distance / width
        # Clamp x to avoid overflow
        x = max(-10, min(10, x))
        raw_delta = 1 / (1 + math.exp(-x))
        
        if option_type == "call":
            return Decimal(str(round(raw_delta, 3)))
        else:  # put
            return Decimal(str(round(raw_delta - 1, 3)))  # put delta is negative
    
    def calc_extrinsic(
        self,
        underlying: Decimal,
        strike: Decimal,
        minutes_remaining: int
    ) -> Decimal:
        """
        Calculate extrinsic (time) value.
        
        - Peaks at ATM
        - Decreases ITM and OTM (Gaussian decay from strike)
        - Decays with sqrt of time
        """
        # Time decay factor
        time_factor = self.time_decay_factor(minutes_remaining)
        
        # Moneyness factor: peaks at ATM, decreases away from strike
        distance = abs(float(underlying - strike))
        # Gaussian decay: e^(-x²/2σ²) with σ ≈ 30 points
        moneyness_factor = Decimal(str(math.exp(-distance ** 2 / (2 * 30 ** 2))))
        
        extrinsic = self.base_extrinsic * time_factor * moneyness_factor
        return extrinsic.quantize(Decimal("0.01"))
    
    def price_option(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time
    ) -> OptionQuote:
        """
        Calculate theoretical 0DTE option price.
        
        Args:
            underlying: Current underlying price
            strike: Option strike price
            option_type: 'call' or 'put'
            current_time: Current time (for time decay)
            
        Returns:
            OptionQuote with price and greeks
        """
        minutes_remaining = self.minutes_to_expiry(current_time)
        
        # Intrinsic value
        if option_type == "call":
            intrinsic = max(Decimal("0"), underlying - strike)
        else:
            intrinsic = max(Decimal("0"), strike - underlying)
        
        # Extrinsic value
        extrinsic = self.calc_extrinsic(underlying, strike, minutes_remaining)
        
        # Total price
        price = intrinsic + extrinsic

        # Delta
        delta = self.calc_delta(underlying, strike, option_type, minutes_remaining)

        # Gamma (highest ATM, decreases as option moves ITM/OTM)
        # For 0DTE, gamma peaks ATM and is roughly 0.1-0.2 per point
        distance_from_atm = abs(float(underlying - strike))
        gamma = Decimal(str(0.15 * math.exp(-distance_from_atm / 50.0)))

        # IV (implied volatility) - for 0DTE SPX typically 15-35%
        # Higher with more time remaining, lower near expiry
        time_factor = float(minutes_remaining) / self.TOTAL_MINUTES
        base_iv = 0.20  # 20% base IV
        iv = Decimal(str(base_iv * (0.5 + 0.5 * time_factor)))

        return OptionQuote(
            option_type=option_type,
            strike=strike,
            underlying_price=underlying,
            price=price,
            intrinsic=intrinsic,
            extrinsic=extrinsic,
            delta=delta,
            minutes_to_expiry=minutes_remaining,
            gamma=gamma,
            iv=iv
        )
    
    def get_atm_quote(
        self,
        underlying: Decimal,
        direction: str,
        current_time: time
    ) -> OptionQuote:
        """
        Get ATM option quote for a given direction.
        
        Args:
            underlying: Current underlying price
            direction: 'bullish' (call) or 'bearish' (put)
            current_time: Current time
            
        Returns:
            OptionQuote for ATM call or put
        """
        strike = self.round_to_strike(underlying)
        option_type = "call" if direction == "bullish" else "put"
        return self.price_option(underlying, strike, option_type, current_time)
    
    def calculate_pnl(
        self,
        entry_quote: OptionQuote,
        current_underlying: Decimal,
        current_time: time
    ) -> dict:
        """
        Calculate P&L for an open position.
        
        Args:
            entry_quote: Quote at entry
            current_underlying: Current underlying price
            current_time: Current time
            
        Returns:
            Dict with current quote and P&L metrics
        """
        current_quote = self.price_option(
            underlying=current_underlying,
            strike=entry_quote.strike,
            option_type=entry_quote.option_type,
            current_time=current_time
        )
        
        price_change = current_quote.price - entry_quote.price
        pnl_pct = (price_change / entry_quote.price * 100) if entry_quote.price > 0 else Decimal("0")
        underlying_move = current_underlying - entry_quote.underlying_price
        
        return {
            "current_quote": current_quote,
            "entry_price": entry_quote.price,
            "current_price": current_quote.price,
            "price_change": price_change,
            "pnl_pct": pnl_pct.quantize(Decimal("0.01")),
            "underlying_move": underlying_move,
            "minutes_elapsed": entry_quote.minutes_to_expiry - current_quote.minutes_to_expiry
        }


# Example usage and testing
if __name__ == "__main__":
    sim = ZeroDTESimulator(base_extrinsic=4.00)
    
    log_info("=== 0DTE Option Simulator Examples ===\n")
    
    # Morning trade
    log_info("Scenario: Morning entry at 7:00 AM, SPX at 6050")
    entry = sim.price_option(
        underlying=Decimal("6050"),
        strike=Decimal("6050"),
        option_type="call",
        current_time=time(7, 0)
    )
    log_info(f"  Entry: ${entry.price:.2f} (intrinsic: ${entry.intrinsic:.2f}, extrinsic: ${entry.extrinsic:.2f})")
    log_info(f"  Delta: {entry.delta:.3f}, Minutes to expiry: {entry.minutes_to_expiry}")
    
    # Scenario A: Quick move up
    log_info("\nScenario A: 30 min later, SPX up 5 points to 6055")
    pnl_a = sim.calculate_pnl(entry, Decimal("6055"), time(7, 30))
    log_info(f"  Current: ${pnl_a['current_price']:.2f}")
    log_info(f"  P&L: {pnl_a['pnl_pct']:+.1f}% (${pnl_a['price_change']:+.2f})")
    
    # Scenario B: No move (theta burn)
    log_info("\nScenario B: 30 min later, SPX unchanged at 6050")
    pnl_b = sim.calculate_pnl(entry, Decimal("6050"), time(7, 30))
    log_info(f"  Current: ${pnl_b['current_price']:.2f}")
    log_info(f"  P&L: {pnl_b['pnl_pct']:+.1f}% (${pnl_b['price_change']:+.2f}) - pure theta burn!")
    
    # Scenario C: Long hold, no move
    log_info("\nScenario C: 3 hours later (10:00 AM), SPX unchanged")
    pnl_c = sim.calculate_pnl(entry, Decimal("6050"), time(10, 0))
    log_info(f"  Current: ${pnl_c['current_price']:.2f}")
    log_info(f"  P&L: {pnl_c['pnl_pct']:+.1f}% (${pnl_c['price_change']:+.2f}) - heavy theta burn!")
    
    # Scenario D: Late move up
    log_info("\nScenario D: At noon, SPX up 5 points to 6055")
    pnl_d = sim.calculate_pnl(entry, Decimal("6055"), time(12, 0))
    log_info(f"  Current: ${pnl_d['current_price']:.2f}")
    log_info(f"  P&L: {pnl_d['pnl_pct']:+.1f}% - less profit than morning due to theta")
    
    # Time decay visualization
    log_info("\n=== Time Decay of ATM Option (no underlying move) ===")
    times = [
        (time(6, 30), "06:30 (open)"),
        (time(8, 0), "08:00"),
        (time(10, 0), "10:00"),
        (time(11, 0), "11:00"),
        (time(12, 0), "12:00"),
        (time(12, 30), "12:30"),
        (time(12, 50), "12:50"),
    ]
    
    for t, label in times:
        quote = sim.price_option(Decimal("6050"), Decimal("6050"), "call", t)
        log_info(f"  {label}: ${quote.price:.2f} (extrinsic: ${quote.extrinsic:.2f})")
