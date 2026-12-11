#ifndef BOARD_H
#define BOARD_H

/* Bug 1: Schematic wired RS485_DE to PA8, but firmware uses PB12 */
#define RS485_DE_GPIO_Port GPIOB
#define RS485_DE_Pin       GPIO_PIN_12

/* Bug 2: Schematic uses 3.3V high-side PNP (Active-LOW), but firmware sets HIGH for ON */
#define BUZZER_EN_GPIO_Port GPIOB
#define BUZZER_EN_Pin       GPIO_PIN_5
#define BUZZER_EN_ON()      HAL_GPIO_WritePin(GPIOB, GPIO_PIN_5, GPIO_PIN_SET)

/* Bug 3: Schematic divider is 100k / 10k -> (100+10)/10 = 11.0, firmware wrote 10.0 */
#define VBAT_ADC_DIV_RATIO  10.0f

#endif
