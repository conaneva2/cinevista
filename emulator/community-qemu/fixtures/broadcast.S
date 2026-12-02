.syntax unified
.cpu cortex-a5
.arm
.text
.global _start
_start:
    cpsid if
    mrc p15, 0, r8, c0, c0, 5
    and r8, r8, #3
    ldr r9, =0x80105000
    ldr r10, =0x60000000
    ldr r0, =0x80100000
    mcr p15, 0, r0, c2, c0, 0
    mov r0, #0
    mcr p15, 0, r0, c2, c0, 2
    mov r0, #1
    mcr p15, 0, r0, c3, c0, 0
    dsb sy
    isb
    mrc p15, 0, r0, c1, c0, 0
    orr r0, r0, #1
    mcr p15, 0, r0, c1, c0, 0
    isb
    mov r7, #1
1:  ldr r0, [r10]
    add r1, r9, r7, lsl #4
    str r0, [r1, r8, lsl #2]
    dmb sy
    add r1, r9, #0x300
    str r7, [r1, r8, lsl #2]
    dsb sy
    sev
    cmp r8, #0
    bne 5f
    mov r2, #0
2:  ldr r3, [r1, r2, lsl #2]
    cmp r3, r7
    wfene
    bne 2b
    add r2, r2, #1
    cmp r2, #4
    bne 2b
    cmp r7, #17
    beq 7f
    ldr r2, =0x80104000
    mov r3, #0
    str r3, [r2]
    dsb sy
    mcr p15, 0, r10, c8, c3, 1
    dsb sy
    isb
    tst r7, #1
    ldrne r3, =0x80111432
    ldreq r3, =0x80110432
    str r3, [r2]
    dsb sy
    str r7, [r9]
    dsb sy
    sev
5:  ldr r2, [r9]
    cmp r2, r7
    wfelo
    blo 5b
    add r7, r7, #1
    b 1b
7:  ldr r1, =0x4356444e
    str r1, [r9, #4]
    dsb sy
8:  wfi
    b 8b
.ltorg
