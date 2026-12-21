package com.comong.backend.domain.dialogue.dto;

import java.util.List;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import io.swagger.v3.oas.annotations.media.Schema;

/** 선택형은 서버 카탈로그의 신호를 사용하고, 등대지기 자유 발화는 게임이 분류한 신호를 받는다. */
public record SelectedChoiceRequest(
        @Schema(description = "선택지 의도 식별자 (FE 카탈로그)", example = "mood_worried")
                @NotBlank
                @Size(max = 64)
                String choiceIntentId,
        @Schema(description = "선택지 문구 최대 256자, FREE_INPUT 발화 최대 500자", example = "걱정돼요")
                @NotBlank
                @Size(max = 500)
                String text,
        @Schema(description = "감정 강도 0~3", example = "2") @Min(0) @Max(3) short intensity,
        @Schema(description = "선택에 부여된 concern 신호 목록", example = "[\"worry_present\"]")
                @NotNull
                @Size(max = 20)
                List<@NotBlank @Size(max = 64) String> concernFlags,
        @Schema(description = "선택에 부여된 보호 요인 목록", example = "[\"emotion_named\"]")
                @NotNull
                @Size(max = 20)
                List<@NotBlank @Size(max = 64) String> protectiveFactors) {

    public boolean freeInput() {
        return "FREE_INPUT".equals(choiceIntentId);
    }
}
