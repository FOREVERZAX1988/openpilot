#include "selfdrive/pandad/pandad.h"

#include <cstdlib>

#include "openpilot/cereal/messaging/messaging.h"
#include "common/swaglog.h"

// configureSafetyMode runs from the 10 Hz panda-state block; 30 ticks is ~3 s.
static constexpr int SAFETY_CONFIG_RETRY_TICKS = 30;

void PandaSafety::configureSafetyMode(bool is_onroad) {
  if (is_onroad && !safety_configured_) {
    // Re-arm the multiplexing setup when the first attempt has not landed after
    // ~3 s. A panda pinned in ELM327/noOutput never sends the LKAS heartbeat and
    // VAG EPS latches EPS_HCA_Status=fault, which openpilot reports as "LKAS
    // Fault: Restart Car to Engage" for the rest of the drive (2026-11-08 Macan:
    // panda stayed noOutput from ignition, EPS went 3->2 after 0.69 s).
    if (initialized_ && ++retry_ticks_ >= SAFETY_CONFIG_RETRY_TICKS) {
      initialized_ = false;
      retry_ticks_ = 0;
    }
    updateMultiplexingMode();

    auto car_params = fetchCarParams();
    if (!car_params.empty()) {
      LOGW("got %lu bytes CarParams", car_params[0].size());
      LOGW("got %lu bytes CarParamsSP", car_params[1].size());
      safety_configured_ = setSafetyMode(car_params);
      if (safety_configured_) {
        retry_ticks_ = 0;
      }
    }
  } else if (!is_onroad) {
    initialized_ = false;
    safety_configured_ = false;
    log_once_ = false;
    retry_ticks_ = 0;
  }
}

void PandaSafety::updateMultiplexingMode() {
  if (!initialized_) {
    prev_obd_multiplexing_ = false;
    panda_->set_safety_model(cereal::CarParams::SafetyModel::ELM327, 1U);
    initialized_ = true;
  }

  bool obd_multiplexing_requested = params_.getBool("ObdMultiplexingEnabled");
  if (obd_multiplexing_requested != prev_obd_multiplexing_) {
    const uint16_t safety_param = obd_multiplexing_requested ? 0U : 1U;
    panda_->set_safety_model(cereal::CarParams::SafetyModel::ELM327, safety_param);
    prev_obd_multiplexing_ = obd_multiplexing_requested;
    params_.putBool("ObdMultiplexingChanged", true);
  }
}

std::vector<std::string> PandaSafety::fetchCarParams() {
  // ControlsReady implies card finished fingerprinting and wrote CarParams for
  // this drive. FirmwareQueryDone carries CLEAR_ON_ONROAD_TRANSITION too, so the
  // manager's onroad sweep can clear it *after* card's single write; gating on it
  // then pins panda in ELM327/noOutput until the next reboot (2026-11-08 Macan:
  // three ignition cycles with no safety model, EPS latched LKAS fault).
  if (!params_.getBool("ControlsReady")) {
    return {};
  }

  if (!log_once_) {
    LOGW("Controls ready, taking CarParams for the safety model");
    log_once_ = true;
  }
  std::string car_params = params_.get("CarParams");
  std::string car_params_sp = params_.get("CarParamsSP");
  if (car_params.empty() || car_params_sp.empty()) {
    return {};
  }
  return {car_params, car_params_sp};
}

// TODO-SP: Use structs instead of vector
bool PandaSafety::setSafetyMode(const std::vector<std::string> &params_string) {
  AlignedBuffer aligned_buf;
  AlignedBuffer aligned_buf_sp;

  capnp::FlatArrayMessageReader cmsg(aligned_buf.align(params_string[0].data(), params_string[0].size()));
  cereal::CarParams::Reader car_params = cmsg.getRoot<cereal::CarParams>();

  capnp::FlatArrayMessageReader cmsg_sp(aligned_buf_sp.align(params_string[1].data(), params_string[1].size()));
  cereal::CarParamsSP::Reader car_params_sp = cmsg_sp.getRoot<cereal::CarParamsSP>();

  auto safety_configs = car_params.getSafetyConfigs();
  uint16_t alternative_experience = car_params.getAlternativeExperience();
  uint16_t safety_param_sp = car_params_sp.getSafetyParam();

  if (config_index_ >= (int)safety_configs.size()) {
    LOGE("no safetyConfigs[%d] in CarParams, keeping ELM327", config_index_);
    return false;
  }

  cereal::CarParams::SafetyModel safety_model = safety_configs[config_index_].getSafetyModel();
  uint16_t safety_param = safety_configs[config_index_].getSafetyParam();

  LOGW("setting safety model (panda %d): %d, param: %d, alternative experience: %d, param_sp: %d",
       config_index_, (int)safety_model, safety_param, alternative_experience, safety_param_sp);
  panda_->set_alternative_experience(alternative_experience, safety_param_sp);
  panda_->set_safety_model(safety_model, safety_param);

  // zoompilot: the PCM's read of the radar's frame, where card stored one for this car (race_read.py)
  std::string seed = params_.get("RaceReadSeed");
  if (!seed.empty()) {
    uint32_t v = std::strtoul(seed.c_str(), nullptr, 10);
    panda_->set_race_read(v & 0xFFFFU, (v >> 16) & 0xFFFFU);
  }
  return true;
}

bool PandaSafety::getOffroadMode() {
  return params_.getBool("OffroadMode");
}
