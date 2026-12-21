package com.comong.backend.domain.dialogue.dto;

import jakarta.validation.ConstraintValidator;
import jakarta.validation.ConstraintValidatorContext;

import com.comong.backend.domain.dialogue.entity.DialogueTurnGeneratedBy;

/** 자유 대화는 직전 답장을 다음 질문으로 다시 보낸다. 선택형은 기존의 더 짧은 상한을 유지한다. */
public class TurnFieldsValidator
        implements ConstraintValidator<ValidTurnFields, SubmitTurnRequest> {

    @Override
    public boolean isValid(SubmitTurnRequest turn, ConstraintValidatorContext context) {
        if (turn == null || turn.selectedChoice() == null) {
            return true; // 필수 여부는 @NotNull에서 검사
        }

        context.disableDefaultConstraintViolation();
        if (turn.selectedChoice().freeInput()) {
            String source = turn.generatedBy();
            if (source == null) {
                return true; // 구버전은 출처와 답장을 모두 생략할 수 있다.
            }
            if (!DialogueTurnGeneratedBy.CLAUDE.name().equals(source)
                    && !DialogueTurnGeneratedBy.FALLBACK.name().equals(source)) {
                context.buildConstraintViolationWithTemplate("자유 대화 출처는 CLAUDE 또는 FALLBACK이어야 합니다.")
                        .addPropertyNode("generatedBy")
                        .addConstraintViolation();
                return false;
            }
            if (turn.npcResponseText() == null || turn.npcResponseText().isBlank()) {
                context.buildConstraintViolationWithTemplate("출처를 보낼 때는 NPC 답장도 필요합니다.")
                        .addPropertyNode("npcResponseText")
                        .addConstraintViolation();
                return false;
            }
            return true;
        }

        boolean valid = true;
        if (turn.questionText() != null && turn.questionText().length() > 1024) {
            context.buildConstraintViolationWithTemplate("선택형 질문은 최대 1024자입니다.")
                    .addPropertyNode("questionText")
                    .addConstraintViolation();
            valid = false;
        }
        String answer = turn.selectedChoice().text();
        if (answer != null && answer.length() > 256) {
            context.buildConstraintViolationWithTemplate("선택지 문구는 최대 256자입니다.")
                    .addPropertyNode("selectedChoice")
                    .addPropertyNode("text")
                    .addConstraintViolation();
            valid = false;
        }
        return valid;
    }
}
