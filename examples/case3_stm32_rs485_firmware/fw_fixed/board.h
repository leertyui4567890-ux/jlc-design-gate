#ifndef BOARD_H
#define BOARD_H

#define RS485_DE_GPIO_Port GPIOA
#define RS485_DE_Pin       GPIO_PIN_8

#define BUZZER_EN_GPIO_Port GPIOB
#define BUZZER_EN_Pin       GPIO_PIN_5
#define BUZZER_EN_ON()      HAL_GPIO_WritePin(GPIOB, GPIO_PIN_5, GPIO_PIN_RESET)

#define VBAT_ADC_DIV_RATIO  11.0f

#endif
