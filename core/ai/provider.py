from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

class ViralScoreBreakdown(BaseModel):
    hook_strength: int = Field(ge=0, le=100, description="Hook Strength (20%)")
    curiosity: int = Field(ge=0, le=100, description="Curiosity (15%)")
    money_cuan: int = Field(ge=0, le=100, description="Money / Cuan focus (15%)")
    tension: int = Field(ge=0, le=100, description="Tension / Stakes (15%)")
    surprise: int = Field(ge=0, le=100, description="Surprise element (10%)")
    emotion: int = Field(ge=0, le=100, description="Emotion / Reaction (10%)")
    debate_potential: int = Field(ge=0, le=100, description="Debate / Controversy (10%)")
    payoff: int = Field(ge=0, le=100, description="Payoff / Resolution (5%)")

class ClipCandidate(BaseModel):
    id: Optional[str] = None
    start: float = Field(description="Start timestamp in seconds")
    end: float = Field(description="End timestamp in seconds")
    duration: float = Field(description="Duration in seconds (30-60s)")
    category: str = Field(description="Category e.g. ENTRY, SELL, CUT_LOSS, PREDICTION, CUAN, EMOTION")
    hook: str = Field(description="Catchy hook description or title")
    opening_sentence: str = Field(description="First spoken sentence")
    closing_sentence: str = Field(description="Last spoken sentence")
    viral_score: int = Field(ge=0, le=100, description="Overall Viral Score (0-100)")
    score_breakdown: Optional[ViralScoreBreakdown] = None
    reason: str = Field(description="Why people stop scrolling on this clip")
    comment_potential: str = Field(description="Why viewers will leave comments / debate")
    must_post_first: bool = False
    text_overlay: str = Field(default="", description="Suggested on-screen headline (max ~6 words)")
    short_caption: str = Field(default="", description="Suggested post caption")
    # True when the AI's quoted opening/closing sentence was found verbatim in the transcript
    opening_verified: bool = False
    closing_verified: bool = False

class AIProvider(ABC):
    """Abstract base class for AI Viral Analysis Providers."""

    @abstractmethod
    async def analyze_viral_clips(
        self,
        transcript_data: Dict[str, Any],
        model: Optional[str] = None,
        custom_instructions: Optional[str] = None
    ) -> List[ClipCandidate]:
        """
        Analyze transcript and return 5-10 structured clip candidates
        ranked by viral score.
        """
        pass

    @abstractmethod
    async def test_connection(self) -> Dict[str, Any]:
        """Test if the AI provider credentials and network connection are valid."""
        pass
