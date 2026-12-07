        if (field.spec.value.kind == MAUS_VALUE_TEXT_TOKEN ||
            field.spec.value.kind == MAUS_VALUE_TEXT_LIST_TOKEN) {
          auto token = field.spec.value.data.u64;
          auto &retained = host_.blob(token);
          d->tokens.push_back(token);
          ++retained.references;
        }
