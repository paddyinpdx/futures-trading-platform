"""Native trade-setup assessment — on-demand advisory scorecard.

Public surface: AssessmentService.assess(). Everything else is internal
(_gather = async fact collection, _factors/_lean = pure scoring). Design:
plans/native-trade-setup-assessment.md.
"""

from services.assessment.assessment_service import AssessmentService

__all__ = ["AssessmentService"]
