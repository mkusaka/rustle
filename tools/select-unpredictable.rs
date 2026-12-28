        sym::select_unpredictable
            if matches!(ret.layout().backend_repr,
                BackendRepr::Scalar(_) | BackendRepr::ScalarPair { .. }) =>
        {
            // std::hint selects both pointers and MaybeUninit<T> values,
            // then handles the unselected drop itself. Keep the intrinsic
            // free of drops and select only the represented fields.
            intrinsic_args!(fx, args => (condition, yes, no); intrinsic);
            let condition = condition.load_scalar(fx);
            let layout = ret.layout();
            let selected = if let BackendRepr::ScalarPair { .. } = layout.backend_repr {
                let (a, b) = yes.load_scalar_pair(fx);
                let (c, d) = no.load_scalar_pair(fx);
                let first = fx.bcx.ins().select(condition, a, c);
                let second = fx.bcx.ins().select(condition, b, d);
                CValue::by_val_pair(first, second, layout)
            } else {
                let a = yes.load_scalar(fx);
                let b = no.load_scalar(fx);
                CValue::by_val(fx.bcx.ins().select(condition, a, b), layout)
            };
            ret.write_cvalue(fx, selected);
        }
