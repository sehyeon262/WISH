package com.comong.backend.domain.dialogue.dto;

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

import jakarta.validation.Constraint;
import jakarta.validation.Payload;

/** 같은 턴의 선택지 ID에 따라 달라지는 제약을 원래 요청 필드에 표시한다. */
@Target(ElementType.TYPE)
@Retention(RetentionPolicy.RUNTIME)
@Constraint(validatedBy = TurnFieldsValidator.class)
public @interface ValidTurnFields {
    String message() default "대화 유형에 맞지 않는 입력입니다.";

    Class<?>[] groups() default {};

    Class<? extends Payload>[] payload() default {};
}
