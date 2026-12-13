# Panasonic DC-S5 原厂首尾连选

适用机型为初代 Panasonic DC-S5，固件 V2.90，已安装 Luminol V3。

1. 将包内 MODS/pbbatch.s5p 复制到 SD 卡的 MODS 目录。
2. 在卡上现有 MODS/LIST.TXT 另起一行添加 pbbatch.s5p。保留其他插件的加载项。如果曾安装 pbcheck、pbrange、pbmark 测试组件，可在对应行前加 # 停用。
3. 开机后在 Luminol 的「原厂首尾连选」打开「首尾连选」。开关会记住上次设置。
4. 以后直接在相机回放进入原厂「多张删除」。选择起点、终点缩略图，也可以移动焦点后按 MENU/SET。等勾选完成，在原厂页面核对，然后按 DISP. 进行原厂删除确认。

从起点最多检查 100 张，支持反向和跨页。跳过带星、受保护、只读或无法验证的照片。RAW+JPG 配对按一张处理，两份文件均需通过检查。

## Build and host tests

Build with the standard Luminol V3 plugin build. Add pbbatch.s5p to the existing
MODS/LIST.TXT to load the optional plugin. The first-run toggle is off.

```sh
python3 tests/make_pbbatch_fixtures.py /tmp/pbbatch
cc -std=c11 -O2 -Wall -Wextra -Werror -DS5_HOST_TEST -Isdk/include -Iloader tests/test_batch_flow.c -o /tmp/pbbatch/flow
/tmp/pbbatch/flow /tmp/pbbatch/jpeg.hdr /tmp/pbbatch/raw.hdr
cc -std=c11 -O2 -Wall -Wextra -Werror tests/test_batch_nav.c -o /tmp/pbbatch/nav
/tmp/pbbatch/nav
```

The native playback integration is tied to the DC-S5 V2.90 layout. The
timer indexes the card and reads rating headers synchronously while the
range is being checked. The slow-card timing budget has yet to be measured.
The camera's native confirmation remains required.
