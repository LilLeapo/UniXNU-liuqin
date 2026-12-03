/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <IOKit/IOService.h>
#include <libkern/OSKextLib.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>
#include "PongPlatformResources.h"
extern kmod_info_t g_kernel_kmod_info;
#include "../PongBootCapture/PongBootCapture.h"
#include "../PongUsb/PongUsbDevice.h"
extern "C" {
#ifndef LIUQIN_M81
void PongAudioServiceStaticInit(void);
bool pong_audio_service_classes_ready(void) {
 static uint32_t state;
 uint32_t expected=0;
 if(__atomic_compare_exchange_n(&state,&expected,1,false,__ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE)) {
  void *h=OSMetaClass::preModLoad(g_kernel_kmod_info.name);
  if(!h){__atomic_store_n(&state,3,__ATOMIC_RELEASE);return false;}
  PongAudioServiceStaticInit();
  __atomic_store_n(&state,OSMetaClass::postModLoad(h)==0?2u:3u,__ATOMIC_RELEASE);
 }
 // Never repeat partially failed C++ meta-class constructors or wait on
 // another optional caller. Actual endpoint publication stays independent.
 return __atomic_load_n(&state,__ATOMIC_ACQUIRE)==2;
}
void sheng_audio_probe(void);
#else
// liuqin links no audio service: PongAudio.cpp (TFA9873) and PongAudioService.cpp
// are pong-only, and drivers/PongUsb/PongUsbMux.h is compiled only inside
// PongAudioService.cpp. Without it the USB Mux function does not exist here, so
// publish refuses and PongUsb keeps muxEnabled false and serves the CDC console
// alone. Every other entry point is reached only with muxEnabled set.
bool pong_usb_mux_publish(void) {
 IOLog("PongUSB Mux: not linked in the liuqin build; CDC console only\n");
 return false;
}
void pong_usb_mux_session(bool) {}
bool pong_usb_mux_receive(const void *,unsigned) { return false; }
bool pong_usb_mux_can_receive(unsigned) { return false; }
bool pong_usb_mux_bridge_ready(void) { return false; }
void pong_usb_mux_attached(bool) {}
bool pong_usb_mux_serial(char *,unsigned) { return false; }
unsigned pong_usb_mux_transmit(void *,unsigned) { return 0; }
#endif
void sheng_adsp_probe(void);
void sheng_battery_start(void);
void PongBatteryStaticInit(void);
volatile int32_t native_battery_stats[16];
// Same storage rule as the battery record above: PongUsbDevice.h only declares
// it, so the definition has to live in a translation unit that is actually
// linked. PongUsbDevice.h is included at the top of this file.
volatile int32_t native_usb_stats[16];
void pong_power_start_optional(void) {
 pong_rpmh_init();
 // Register the transport classes independently of ADSP readiness. Actual
 // USB/audio services still publish only after their own hardware succeeds.
 //
 // USB owns no meta-class: PongUsb::publish() only instantiates a plain
 // IOService, and its worker waits for UFS on its own thread. Gating it on the
 // audio registration therefore coupled the only debug transport to an
 // unrelated optional subsystem, and any audio failure left the port dead with
 // no way to observe the reason. Start it first so the transport exists before
 // anything that can abort this thread runs.
 PongUsb::start();
#ifndef LIUQIN_M81
 (void)pong_audio_service_classes_ready();
#endif
 unsigned enabled=0;PE_parse_boot_argn("pong_adsp",&enabled,sizeof(enabled));
 if(enabled!=2)return;
 static uint32_t started;
 if(__atomic_exchange_n(&started,1,__ATOMIC_ACQ_REL))return;
 sheng_adsp_probe();
 // DSP channel registration is ready synchronously; remote opens follow
 // only after firmware and PAS prerequisites complete on its worker.
 void *h=OSMetaClass::preModLoad(g_kernel_kmod_info.name);
 if(h){PongBatteryStaticInit();if(!OSMetaClass::postModLoad(h))sheng_battery_start();}
#ifndef LIUQIN_M81
 sheng_audio_probe();
#endif
}
}
