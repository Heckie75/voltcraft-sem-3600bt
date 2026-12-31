# API of Voltcraft 3600 BT

## Initialisation and authorisation  

Before you can push commands to the smart meter it is required to synchronize time and authorize by using a secret key. 

The vendor service is `0000fee0-494c-4f47-4943-544543480000`.
Commands and command notifications use characteristic `0000fee3-494c-4f47-4943-544543480000` (`FFE3`).
Realtime measurement notifications use characteristic `0000fee1-494c-4f47-4943-544543480000` (`FFE1`).
Numeric ATT handles shown below are connection-specific observations and are not stable identifiers.

```

Write to command characteristic FFE3

03 e3 07 05 0a 14 1d 26 53 03
|  |  |  |  |  |  |  |  |  +  Byte 9: Secret key (byte 1)
|  |  |  |  |  |  |  |  + Byte 8: Secret key (byte 2)
|  |  |  |  |  |  |  + Byte 7: Seconds in hex 
|  |  |  |  |  |  + Byte 6: Minute in hex
|  |  |  |  |  + Byte 5: Hour of day in hex   
|  |  |  |  + Byte 4: Day in month in hex
|  |  |  + Byte 3: Month in hex, where 01 is January and 0C is December
|  |  + Byte 2: Year in hex (byte 1)
|  + Byte 1: Year in hex (byte 2)
+ Byte 0: Command, "03" for setting time
```

See blog [Voltcraft SEM-3600BT, Who needs security?](https://pushstack.wordpress.com/2018/01/25/voltcraft-sem-3600bt-who-needs-security/) in order to understand how the security code is calculated.

## Enable / Disable command notifications

The device does not send responses until notifications are enabled on the command characteristic
(`FFE3`). Use the platform's GATT notification subscription mechanism, or write `01 00` to the
characteristic's CCCD when working directly with ATT. This is not a command packet.

```
01 00
|  + 00 = notifications disabled, 01 = notifications enabled
```

## Power
### Turn power on

```
Write to command characteristic FFE3
04 01
```

### Turn power off
```
Write to command characteristic FFE3
04 00
```

## Schedulers
### Request scheduler setting
```
Write to command characteristic FFE3

0e 00 00 05
|  |  |  + always "05"
|  |  + always "00"
|  + ID of timer to query, 00 - 05
+ Command, "0e" for quering time
```

### Interprete scheduler notification
```
Notification from command characteristic FFE3
value:
0e 00 00 82 81 02 03 04
0e id 00 dd ah mm hh mm
|  |  |  |  |  |  |  + End minutes
|  |  |  |  |  |  + Bit 8: Action (1 = turn on, 0 = turn off)
|  |  |  |  |  |    Bit 1 - 7: End hours
|  |  |  |  |  + Start minutes
|  |  |  |  + Bit 8: Action (1 = turn on, 0 = turn off), 
|  |  |  |    Bit 1 - 7: Start hours
|  |  |  + Activate: Bit 1: Sun 
|  |  |              Bit 2: Mon 
|  |  |              Bit 3: Tue 
|  |  |              Bit 4: Wed 
|  |  |              Bit 5: Thu
|  |  |              Bit 6: Fri
|  |  |              Bit 7: Sat
|  |  |              Bit 8: Active (1=active, 0=inactive)
|  |  + always "00"
|  + ID of scheduler, 0 - 5
+ "0e" notification for scheduler
```

### Set scheduler
```
Write to command characteristic FFE3
0c 00 00 82 81 02 03 04
0c id 00 dd ah mm hh mm
|  |  |  |  |  |  |  + End minutes
|  |  |  |  |  |  + Bit 8: Action (1 = turn on, 0 = turn off)
|  |  |  |  |  |    Bit 1 - 7: End hours
|  |  |  |  |  + Start minutes
|  |  |  |  + Bit 8: Action (1 = turn on, 0 = turn off), 
|  |  |  |    Bit 1 - 7: Start hours
|  |  |  + Activate: Bit 1: Sun 
|  |  |              Bit 2: Mon 
|  |  |              Bit 3: Tue 
|  |  |              Bit 4: Wed 
|  |  |              Bit 5: Thu
|  |  |              Bit 6: Fri
|  |  |              Bit 7: Sat
|  |  |              Bit 8: Active (1=active, 0=inactive)
|  |  + always "00"
|  + ID of scheduler, 0 - 5
+ "0c" command for setting scheduler
```

ah - action and hours in hex, hours 0 - 23
     turn on: 128 + hh
     turn off: hh

### Reset scheduler

```
Write to command characteristic FFE3
0c id 00 00 00 00 00 00
```

## Countdown

### Set countdown
```
Write to command characteristic FFE3
06 ah mm
|  |  + minutes in hex, 0 - 59 
|  + action and hours in hex, hours 0 - 23
|    Bit 8: 1 = turn on, 0 = turn off
|    Bit 1 - 7: Hours
+ "06" for set countdown command
```

## Reset countdown

```
Write to command characteristic FFE3
06 00 00
```

### Interprete countdown notification

If countdown is running and you have subscribed for command notifications, you get permanent - probably every second - a notification like this: 

```
Notification from command characteristic FFE3
value: 
06 ah mm ss
|  |  |  + seconds, 0 - 59
|  |  + minutes, 0 - 59
|  + action and hours, hours 0 - 23
|    Bit 8: 1 = turn on, 0 = turn off
|    Bit 1 - 7: Hours
+ "06" for set countdown command

```

## Overload

### Set overload

```
Write to command characteristic FFE3
15 c0 b0 04
15 aa ww ww
|  |  |  + Watt (high byte)
|  |  + Watt (low byte)
|  + Bit 7 (0x80): 1 = turn off
|    Bit 6 (0x40): 1 = buzzer
+ "15" for overload command
```

### Reset overload

```
Write to command characteristic FFE3
15 00 00 00
```


### Request overload setting

```
Write to command characteristic FFE3
16
```

### Interprete overload notification

```
Notification from command characteristic FFE3
value:
16 c0 b0 04
16 aa ww ww
|  |  |  + Watt (high byte)
|  |  + Watt (low byte)
|  + Bit 7 (0x80): 1 = turn off
|    Bit 6 (0x40): 1 = buzzer
+ "16" for overload notification
```

## Standby 

### Set standby

```
Write to command characteristic FFE3
13 aa ww ww
13 00 00 00
|  |  |  + low mark (high byte), here 3.4 Watt
|  |  + low mark (low byte), here 3.4 Watt
|  + Bit 7 (0x80): 1 = turn off
```

### Reset standby

```
Write to command characteristic FFE3
13 00 00 00
```


### Request standby settings

```
Write to command characteristic FFE3
14
```

### Interprete standby notification

```
Notification from command characteristic FFE3
value:
14 80 b0 04
14 aa ww ww
|  |  |  + Watt (high byte)
|  |  + Watt (low byte)
|  + Bit 7 (0x80): 1 = turn off
+ "14" for standby notification
```

The threshold is an unsigned little-endian value in milliwatts. For example,
`0x0D48` represents `3.4 W`. The implementation writes
`floor(threshold_in_watts * 1000)` and decodes the value by dividing it by
`1000`.


## Realtime measurement

### Enable / Disable realtime measurement notifications

In order to get realtime measurements you must enable notifications on
characteristic `FFE1` using the platform's GATT notification subscription
mechanism, or by writing `01 00` to its CCCD when working directly with ATT.
This is not a measurement command.

```
01 00
|  + 00 = notifications disabled, 01 = notifications enabled
```

### Interprete realtime measurement notification

```
Notification from measurement characteristic FFE1
value:
01 03 23 85 01 00 34 01 42 77 01 05 18 02 49 97
ss uv vv vv ua aa aa uw ww ww up pp pp uf ff ff

ss - State bits
Bit 0 (0x01) = power on
Bit 1 (0x02) = countdown active
Both bits may be set at the same time.

uv, ua, uw, up, uf define count of digits before comma

1 -> 0.000
2 -> 00.00
3 -> 000.0
4 -> 00000
other: use the implementation formula below

v - Voltage
a - Ampere
w - Watts
p - Power factor
f - Frequency

```
**Note** Measured data is just in decimal instead of hex!

The realtime scaling is selected by the corresponding `u*` byte in the
packet; it is not calculated from the measured value's magnitude. The two
value bytes contain four decimal digits packed as nibbles:
`1000*d1 + 100*d2 + 10*d3 + d4`. Divide that number by
`10^(4 - u*)`; for example, `u* = 3` means one decimal place. This is
separate from recorded measurements, whose raw values are always divided by
`10.0`.

## Take snapshot w/o authorization

This is a raw-device feature documented for reference. It is not implemented
by the Python package, which obtains realtime measurements through the
authenticated notification characteristic described above.

```
gatttool -b D0:39:72:BB:AE:EC --char-read -a 0x15
Characteristic value/descriptor: 23 62 82 03 67 84 00 04 28 04 92 89 05 00 24 00 00 00 00
                                 23 52 57 00 00 00 00 00 00 10 00 00 04 99 87 00 00 00 00
                                 V  V  V  A  A  A  W  W  W  PF PF PF  f ff ff
```
see https://wiki.volkszaehler.org/hardware/channels/meters/power/wittech_witenergy_e100


## Recorded measurements on hourly base

### Request stored measurement

```
01 00 00 05
|  |  |  + Amount of records from starting hour to future (range from 1 to 8)
|  |  | Start of timeframe, byte 2
|  + Start of timeframe, byte 1, shift hours back from now (0 = latest full hour not current!)
+ Command, "01" for quering data on houry base
```


### Interprete stored measerment notification

```
Notification from command characteristic FFE3
value: 01 00 00 07 14 00 00 00 00 00 00 00 00 00 20 00 20 00
                                    |  |   | |  7     6     5     4     3     2     1  
                                    |  |   | |  |     |     |     |     |     |     + R1: 3.2 Wh
                                    |  |   | |  |     |     |     |     |     |     + R2: 3.2 Wh
                                    |  |   | |  |     |     |     |     |     |     + R3: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R4: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R5: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R6: 0.0 Wh
                                    |  |   | |  + R7: 2.0 Wh
                                    |  |   | + Avail. records in this notification
                                    |  +---+ Requested Timeframe (2 bytes)
                                    + "01" Notification for recorded data on hourly base
```

## Recorded measurements on minute base

### Request stored measurement

```
02 00 00 05
|  |  |  + Amount of records from starting minute to future (range from 1 to 8)
|  |  | Start of timeframe, byte 2
|  + Start of timeframe, byte 1, shift minutes back from now (0 = latest full minute not current!)
+ Command, "02" for quering data on minute base
```

### Interprete stored measerment notification

```
Notification from command characteristic FFE3
value: 02 00 00 07 14 00 00 00 00 00 00 00 00 00 20 00 20 00
                                    |  |   | |  7     6     5     4     3     2     1  
                                    |  |   | |  |     |     |     |     |     |     + R1: 3.2 Wh
                                    |  |   | |  |     |     |     |     |     |     + R2: 3.2 Wh
                                    |  |   | |  |     |     |     |     |     |     + R3: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R4: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R5: 0.0 Wh
                                    |  |   | |  |     |     |     |     |     |     + R6: 0.0 Wh
                                    |  |   | |  + R7: 2.0 Wh
                                    |  |   | + Avail. records in this notification
                                    |  +---+ Requested Timeframe (2 bytes)
                                    + "02" Notification for recorded data on minute base
```

### Request power-on time 
```
Write `18` to command characteristic FFE3

Notification from command characteristic FFE3, value: 18 01 00 00
                                    |  +-----+ 3 bytes of power on time in minutes
                                    + "18" poewr-on time notification
```

### Request total consumption 
```
Write `17` to command characteristic FFE3
Notification from command characteristic FFE3, value: 17 00 00 00 00 00 00 00 00 00 00 00 00 34 15 00 00
                                                                           +---------+ 4 bytes for consumption in Wh
```

### Reset recorded data 
```
Write `19` to command characteristic FFE3, then request `17` and `18`
```
The application clear-history flow sends opcodes `19`, `17`, and `18`.

## Device masterdata

The UUIDs are stable; ATT handles and returned values depend on the device.
The values below are examples.

```
char-read-uuid 00002a00-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 57 69 54 20 50 6f 77 65 72 20 4d 65 74 65 72
=> WiT Power Meter

char-read-uuid 00002a25-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 53 4e 3a 20 30 30 30 30 30 30 00
=> SN: 000000

char-read-uuid 00002a26-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 46 2f 57 3a 20 56 30 31 2e 33 32 00
=> F/W: V01.32

char-read-uuid 00002a27-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 48 2f 57 3a 20 56 30 30 2e 30 30 00
=> H/W: V00.00

char-read-uuid 00002a28-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 53 2f 57 3a 20 56 30 31 2e 31 33 00
=> S/W: V01.13

char-read-uuid 00002a29-0000-1000-8000-00805f9b34fb
handle: device-specific   value: 57 69 74 74 65 63 68 20 43 6f 6d 70 61 6e 79 20 4c 74 64
=> Wittech Company Ltd
```
