-- Drop the denormalized ibkr_(entry|stop|tp)_order_id columns from
-- keryx_brackets. The same facts are stored on keryx_orders, indexed by
-- (bracket_id, order_role). Two writers to one fact (bracket controller
-- update + keryx_orders insert) creates drift risk; collapsing to one
-- source eliminates it.
--
-- Repository reads now synthesize the three fields via LEFT JOINs on
-- keryx_orders, keeping the BracketRow output shape unchanged for
-- consumers (positions reconciler, response models, bracket controller's
-- per-bracket cleanup, etc.). See plans/rename-refactor.md PR3b.
--
-- Precondition (verified by operator before applying): no trades in
-- statuses 'open' / 'pending' / 'closing'. The migration is safe under
-- divergence between the two writers for closed/cancelled trades — those
-- rows are historical and don't need correctness — but a live open trade
-- whose two columns disagreed at drop time would lose the bracket-side
-- value. There were no open trades at the time of this migration.

SET search_path TO public;

ALTER TABLE keryx_brackets DROP COLUMN ibkr_entry_order_id;
ALTER TABLE keryx_brackets DROP COLUMN ibkr_stop_order_id;
ALTER TABLE keryx_brackets DROP COLUMN ibkr_tp_order_id;
